import com.jeequan.jeepay.components.mq.vender.IMQSender;
import lombok.extern.slf4j.Slf4j;
import org.springframework.context.annotation.Primary;
import org.springframework.stereotype.Component;

@Slf4j
@Component
@Primary
public class MockMQSender implements IMQSender {

    @Override
    public void send(String topic, Object payload) {
        log.info("[MockMQ] send topic={}, payload={}", topic, payload);
    }

    @Override
    public void send(String topic, String key, Object payload) {
        log.info("[MockMQ] send topic={}, key={}, payload={}", topic, key, payload);
    }

    @Override
    public void sendDelay(String topic, Object payload, int delayTimeSeconds) {
        log.info("[MockMQ] sendDelay topic={}, payload={}, delay={}", topic, payload, delayTimeSeconds);
    }
}
