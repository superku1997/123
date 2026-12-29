/*
 * Copyright (c) 2021-2031, 河北计全科技有限公司 (https://www.jeequan.com & jeequan@126.com).
 * <p>
 * Licensed under the GNU LESSER GENERAL PUBLIC LICENSE 3.0;
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 * <p>
 * http://www.gnu.org/licenses/lgpl.html
 * <p>
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */
package com.jeequan.jeepay.pay.ctrl;

import com.alibaba.fastjson.JSONObject;
import com.jeequan.jeepay.core.constants.CS;
import com.jeequan.jeepay.core.ctrls.AbstractCtrl;
import com.jeequan.jeepay.core.entity.MchApp;
import com.jeequan.jeepay.core.exception.BizException;
import com.jeequan.jeepay.core.utils.JeepayKit;
import com.jeequan.jeepay.pay.model.MchAppConfigContext;
import com.jeequan.jeepay.pay.rqrs.AbstractMchAppRQ;
import com.jeequan.jeepay.pay.rqrs.AbstractRQ;
import com.jeequan.jeepay.pay.service.ConfigContextQueryService;
import com.jeequan.jeepay.pay.service.ValidateService;
import org.apache.commons.lang3.StringUtils;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.data.redis.core.StringRedisTemplate;

import java.time.Duration;

/*
* api 抽象接口， 公共函数
*
* @author terrfly
* @site https://www.jeequan.com
* @date 2021/6/8 17:28
*/
public abstract class ApiController extends AbstractCtrl {

    @Autowired private ValidateService validateService;
    @Autowired private ConfigContextQueryService configContextQueryService;
    @Autowired @Qualifier("defaultStringRedisTemplate") private StringRedisTemplate stringRedisTemplate;


    /** 获取请求参数并转换为对象，通用验证  **/
    protected <T extends AbstractRQ> T getRQ(Class<T> cls){

        T bizRQ = getObject(cls);

        // [1]. 验证通用字段规则
        validateService.validate(bizRQ);

        return bizRQ;
    }


    /** 获取请求参数并转换为对象，商户通用验证  **/
    protected <T extends AbstractRQ> T getRQByWithMchSign(Class<T> cls){

        //获取请求RQ, and 通用验证
        T bizRQ = getRQ(cls);

        AbstractMchAppRQ abstractMchAppRQ = (AbstractMchAppRQ)bizRQ;

        // [安全] 防重放：reqTime 与服务器时间偏差不得超过 5 分钟
        checkReqTime(bizRQ.getReqTime());

        //业务校验， 包括： 验签， 商户状态是否可用， 是否支持该支付方式下单等。
        String mchNo = abstractMchAppRQ.getMchNo();
        String appId = abstractMchAppRQ.getAppId();
        String sign = bizRQ.getSign();

        if(StringUtils.isAnyBlank(mchNo, appId, sign)){
            throw new BizException("参数有误！");
        }

        MchAppConfigContext mchAppConfigContext = configContextQueryService.queryMchInfoAndAppInfo(mchNo, appId);

        if(mchAppConfigContext == null){
            throw new BizException("商户或商户应用不存在");
        }

        if(mchAppConfigContext.getMchInfo() == null || mchAppConfigContext.getMchInfo().getState() != CS.YES){
            throw new BizException("商户信息不存在或商户状态不可用");
        }

        MchApp mchApp = mchAppConfigContext.getMchApp();
        if(mchApp == null || mchApp.getState() != CS.YES){
            throw new BizException("商户应用不存在或应用状态不可用");
        }

        if(!mchApp.getMchNo().equals(mchNo)){
            throw new BizException("参数appId与商户号不匹配");
        }

        // 验签
        String appSecret = mchApp.getAppSecret();

        // 转换为 JSON
        JSONObject bizReqJSON = (JSONObject)JSONObject.toJSON(bizRQ);
        bizReqJSON.remove("sign");
        if(!sign.equalsIgnoreCase(JeepayKit.getSign(bizReqJSON, appSecret))){
             throw new BizException("验签失败");
        }

        // [安全] 防重放：时间窗只能限制重放的有效期，窗口内原样重发仍需拦截
        checkDuplicateRequest(mchNo, sign);

        return bizRQ;
    }

    /**
     * [安全] 请求去重（nonce）：验签通过后以签名为指纹登记，有效期内同一请求只受理一次。
     * 放在验签之后，避免伪造签名抢占缓存键；验证签名覆盖了除 sign 外的全部参数，
     * 因此签名即请求指纹，商户正常发起的新请求因 reqTime 不同不会重复。
     */
    private void checkDuplicateRequest(String mchNo, String sign) {

        // reqTime 最多可领先服务器 5 分钟，登记窗口取 10 分钟，覆盖请求仍然有效的完整区间
        // 验签大小写不敏感，指纹统一转大写，避免改大小写绕过去重
        String key = "jeepay:req:nonce:" + mchNo + ":" + sign.toUpperCase();
        Boolean first = stringRedisTemplate.opsForValue().setIfAbsent(key, "1", Duration.ofMinutes(10));

        // Redis 异常时 setIfAbsent 直接抛出，按拒绝处理（fail-closed），不放行重复请求
        if (first == null || !first) {
            throw new BizException("重复请求，请勿重复提交");
        }
    }

    /**
     * [安全] 请求时间窗校验，缓解抓包重放。
     * 兼容 13 位毫秒与 10 位秒两种时间戳；允许 5 分钟时钟偏差。
     */
    private void checkReqTime(String reqTime) {

        if (StringUtils.isBlank(reqTime)) {
            throw new BizException("reqTime不能为空");
        }

        long reqMillis;
        try {
            reqMillis = Long.parseLong(reqTime.trim());
        } catch (NumberFormatException e) {
            throw new BizException("reqTime格式错误");
        }

        // 10 位按秒处理
        if (reqMillis < 100000000000L) {
            reqMillis = reqMillis * 1000L;
        }

        if (Math.abs(System.currentTimeMillis() - reqMillis) > 5 * 60 * 1000L) {
            throw new BizException("请求已过期，请检查客户端时间");
        }
    }
}
