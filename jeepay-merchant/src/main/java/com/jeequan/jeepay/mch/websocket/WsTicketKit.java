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
package com.jeequan.jeepay.mch.websocket;

import com.jeequan.jeepay.core.cache.RedisUtil;
import jakarta.websocket.CloseReason;
import jakarta.websocket.Session;
import org.apache.commons.lang3.StringUtils;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/*
 * WebSocket 订阅票据
 *
 * 背景：/api/anon/ws/** 是匿名路径，原先只要知道订单号（形如 P + 日期 + 流水，可枚举）
 * 就能订阅任意订单的状态推送。现在改为：客户端先用登录态调用 /api/wsTicket 换取票据，
 * 握手时以 ?ticket=xxx 带上，服务端校验通过才允许订阅。
 *
 * @date 2026/12/29
 */
public class WsTicketKit {

    private final static Logger logger = LoggerFactory.getLogger(WsTicketKit.class);

    /** 票据有效期（秒）：覆盖扫码/确认的等待时间，同时足够短以限制票据泄露后的影响 */
    private static final long TICKET_TTL_SECONDS = 300;

    private static final String KEY_PREFIX = "jeepay:ws:ticket:";

    /** 握手参数名 */
    private static final String TICKET_PARAM = "ticket";

    /** 生成票据：绑定业务类型 + 业务ID，5 分钟内有效 */
    public static String createTicket(String bizType, String bizId) {

        String ticket = UUID.randomUUID().toString().replace("-", "");
        RedisUtil.setString(buildKey(bizType, bizId, ticket), "1", TICKET_TTL_SECONDS);
        return ticket;
    }

    /** 校验票据：存在且未过期即通过 */
    public static boolean checkTicket(String bizType, String bizId, String ticket) {

        if (StringUtils.isAnyBlank(bizType, bizId, ticket)) {
            return false;
        }
        return RedisUtil.hasKey(buildKey(bizType, bizId, ticket));
    }

    /**
     * 握手校验：票据无效时直接以 1008（策略违规）关闭连接。
     * 三个 WebSocket 服务端统一调用此方法，避免各自实现出现差异。
     */
    public static boolean checkHandshake(Session session, String bizType, String bizId) {

        String ticket = null;
        boolean passed;
        try {
            ticket = getTicket(session);
            passed = checkTicket(bizType, bizId, ticket);
        } catch (Exception e) {
            // 票据存储不可用时按失败处理（fail-closed），不允许降级为放行
            logger.error("ws票据校验异常，按拒绝处理, bizType={}, bizId={}", bizType, bizId, e);
            passed = false;
        }

        if (passed) {
            return true;
        }

        logger.warn("ws握手被拒绝，ticket缺失或无效, bizType={}, bizId={}, ticketLength={}, query={}",
                bizType, bizId, ticket == null ? 0 : ticket.length(), session == null ? null : session.getQueryString());
        try {
            session.close(new CloseReason(CloseReason.CloseCodes.VIOLATED_POLICY, "invalid ticket"));
        } catch (Exception e) {
            logger.info("关闭ws连接异常, bizId={}", bizId, e);
        }
        return false;
    }

    /** 从握手请求的 query 参数中取出 ticket */
    private static String getTicket(Session session) {

        if (session == null) {
            return null;
        }

        // 优先取容器解析好的参数表
        Map<String, List<String>> paramMap = session.getRequestParameterMap();
        if (paramMap != null) {
            List<String> values = paramMap.get(TICKET_PARAM);
            if (values != null && !values.isEmpty()) {
                return values.get(0);
            }
        }

        // 兜底：直接解析握手的 query string
        String query = session.getQueryString();
        if (StringUtils.isBlank(query)) {
            return null;
        }
        for (String pair : StringUtils.split(query, '&')) {
            int idx = pair.indexOf('=');
            if (idx > 0 && TICKET_PARAM.equals(pair.substring(0, idx))) {
                return URLDecoder.decode(pair.substring(idx + 1), StandardCharsets.UTF_8);
            }
        }
        return null;
    }

    private static String buildKey(String bizType, String bizId, String ticket) {
        return KEY_PREFIX + bizType + ":" + bizId + ":" + ticket;
    }

}
