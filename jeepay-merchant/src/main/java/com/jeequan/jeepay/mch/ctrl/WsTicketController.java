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
package com.jeequan.jeepay.mch.ctrl;

import com.jeequan.jeepay.core.constants.ApiCodeEnum;
import com.jeequan.jeepay.core.constants.CS;
import com.jeequan.jeepay.core.entity.MchApp;
import com.jeequan.jeepay.core.entity.PayOrder;
import com.jeequan.jeepay.core.entity.TransferOrder;
import com.jeequan.jeepay.core.model.ApiRes;
import com.jeequan.jeepay.mch.websocket.WsTicketKit;
import com.jeequan.jeepay.service.impl.MchAppService;
import com.jeequan.jeepay.service.impl.PayOrderService;
import com.jeequan.jeepay.service.impl.TransferOrderService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.Parameter;
import io.swagger.v3.oas.annotations.Parameters;
import io.swagger.v3.oas.annotations.enums.ParameterIn;
import io.swagger.v3.oas.annotations.tags.Tag;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/*
 * WebSocket 订阅票据
 *
 * /api/anon/ws/** 为匿名路径，原先凭可枚举的订单号即可订阅他人订单状态。
 * 现在前端先用登录态调用本接口换取短期票据，握手时以 ?ticket= 带上。
 * 换取前会校验该业务数据是否属于当前商户，避免登录用户订阅他人订单。
 *
 * @date 2026/12/29
 */
@Tag(name = "WebSocket订阅票据")
@RestController
@RequestMapping("/api/wsTicket")
public class WsTicketController extends CommonCtrl {

    /** 支付订单订阅 */
    private static final String BIZ_TYPE_PAY_ORDER = "payOrder";
    /** 转账订单订阅 */
    private static final String BIZ_TYPE_TRANSFER_ORDER = "transferOrder";
    /** 渠道用户ID获取 */
    private static final String BIZ_TYPE_CHANNEL_USER_ID = "channelUserId";

    @Autowired private PayOrderService payOrderService;
    @Autowired private TransferOrderService transferOrderService;
    @Autowired private MchAppService mchAppService;

    @Operation(summary = "获取WebSocket订阅票据")
    @Parameters({
            @Parameter(name = "iToken", description = "用户身份凭证", required = true, in = ParameterIn.HEADER),
            @Parameter(name = "type", description = "业务类型：payOrder-支付订单, transferOrder-转账订单, channelUserId-渠道用户ID", required = true),
            @Parameter(name = "bizId", description = "业务ID：订单号 / 转账单号 / 应用ID", required = true)
    })
    @GetMapping
    public ApiRes<String> ticket() {

        String bizType = getValStringRequired("type");
        String bizId = getValStringRequired("bizId");

        if (!checkBelongToCurrentMch(bizType, bizId)) {
            return ApiRes.fail(ApiCodeEnum.SYS_PERMISSION_ERROR);
        }

        return ApiRes.ok(WsTicketKit.createTicket(bizType, bizId));
    }

    /** 校验业务数据是否属于当前登录商户 */
    private boolean checkBelongToCurrentMch(String bizType, String bizId) {

        String mchNo = getCurrentMchNo();

        switch (bizType) {
            case BIZ_TYPE_PAY_ORDER: {
                PayOrder payOrder = payOrderService.getById(bizId);
                return payOrder != null && mchNo.equals(payOrder.getMchNo());
            }
            case BIZ_TYPE_TRANSFER_ORDER: {
                TransferOrder transferOrder = transferOrderService.getById(bizId);
                return transferOrder != null && mchNo.equals(transferOrder.getMchNo());
            }
            case BIZ_TYPE_CHANNEL_USER_ID: {
                MchApp mchApp = mchAppService.getById(bizId);
                return mchApp != null && mchApp.getState() != null
                        && mchApp.getState() == CS.PUB_USABLE && mchNo.equals(mchApp.getMchNo());
            }
            default:
                return false;
        }
    }

}
