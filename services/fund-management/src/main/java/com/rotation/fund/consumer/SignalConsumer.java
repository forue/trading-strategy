package com.rotation.fund.consumer;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.rabbitmq.client.Channel;
import com.rotation.fund.config.RabbitDlqConfig;
import com.rotation.fund.service.AccountNavService;
import com.rotation.fund.service.PositionService;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageBuilder;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.amqp.rabbit.annotation.Exchange;
import org.springframework.amqp.rabbit.annotation.Queue;
import org.springframework.amqp.rabbit.annotation.QueueBinding;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.time.LocalDate;
import java.util.List;
import java.util.Map;

/**
 * 信号消费者：监听 strategy 发布的 signal.generated 事件，
 * 解析 BUY/SELL 信号并调用 PositionService 完成开/平仓，成交后重算当日净值。
 *
 * 可靠性（S7/H4）：
 * - 手动 ACK：全部处理成功才 ACK；任一步失败抛异常 → requeue=false → 进死信队列
 * - 缺 user_id 直接拒收（不再静默记到管理员账号）
 * - 单条信号失败不再"吞掉继续"，整批失败进 DLQ 等待人工处理
 */
@Component
public class SignalConsumer {

    private static final Logger log = LoggerFactory.getLogger(SignalConsumer.class);

    private final PositionService positionService;
    private final AccountNavService accountNavService;
    private final RabbitTemplate rabbitTemplate;
    private final ObjectMapper objectMapper = new ObjectMapper();

    public SignalConsumer(PositionService positionService, AccountNavService accountNavService,
                          RabbitTemplate rabbitTemplate) {
        this.positionService = positionService;
        this.accountNavService = accountNavService;
        this.rabbitTemplate = rabbitTemplate;
    }

    /** 失败消息显式发布到死信队列，带原始 body 与失败原因 */
    private void toDlq(Message message, String reason) {
        try {
            MessageProperties props = new MessageProperties();
            props.setHeader("x-failure-reason", reason == null ? "" : reason.substring(0, Math.min(500, reason.length())));
            props.setHeader("x-original-queue", "fund.signal.queue");
            Message dlqMessage = MessageBuilder.withBody(message.getBody())
                    .andProperties(props).build();
            rabbitTemplate.convertAndSend(RabbitDlqConfig.DLX, RabbitDlqConfig.DLQ, dlqMessage);
        } catch (Exception e) {
            log.error("[SIGNAL_DLQ] 死信发布失败: {}", e.getMessage());
        }
    }

    @RabbitListener(bindings = @QueueBinding(
            value = @Queue(value = "fund.signal.queue", durable = "true"),
            exchange = @Exchange(value = "rotation", type = "topic", durable = "true"),
            key = "signal.generated"))
    public void handleSignal(Message message, Channel channel) throws IOException {
        long deliveryTag = message.getMessageProperties().getDeliveryTag();
        String json = new String(message.getBody(), StandardCharsets.UTF_8);
        Map<String, Object> payload;
        try {
            payload = objectMapper.readValue(json, new TypeReference<Map<String, Object>>() {});
        } catch (Exception e) {
            log.error("[SIGNAL_DLQ] 信号消息解析失败: {}", e.getMessage());
            toDlq(message, e.getMessage());
            channel.basicNack(deliveryTag, false, false);
            return;
        }

        // 缺 user_id 直接拒收（H4）：绝不静默归到管理员账号
        Object userIdObj = payload.get("user_id");
        if (userIdObj == null) {
            log.error("[SIGNAL_DLQ] 信号消息缺少 user_id，拒收");
            toDlq(message, "缺少 user_id");
            channel.basicNack(deliveryTag, false, false);
            return;
        }

        try {
            Long userId = Long.valueOf(userIdObj.toString());
            String strategyType = (String) payload.get("strategy_type");
            Object signalsObj = payload.get("signals");
            if (!(signalsObj instanceof List)) {
                throw new IllegalArgumentException("信号消息缺少 signals 列表");
            }
            List<Map<String, Object>> signals = (List<Map<String, Object>>) signalsObj;

            for (Map<String, Object> s : signals) {
                String direction = (String) s.get("direction");
                String sectorCode = (String) s.get("sector_code");
                String sectorName = s.get("sector_name") != null ? (String) s.get("sector_name") : "";
                String etfCode = s.get("etf_code") != null ? (String) s.get("etf_code") : null;
                BigDecimal positionRatio = s.get("position_ratio") != null
                        ? new BigDecimal(s.get("position_ratio").toString()) : BigDecimal.ZERO;
                BigDecimal currentPrice = s.get("current_price") != null
                        ? new BigDecimal(s.get("current_price").toString()) : null;

                if ("SELL".equals(direction)) {
                    positionService.closePosition(userId, strategyType, sectorCode, currentPrice);
                } else {
                    positionService.openPosition(userId, strategyType, sectorCode, sectorName, etfCode,
                            positionRatio, currentPrice);
                }
            }

            // 成交后净值重算失败也视为整体失败，进 DLQ
            accountNavService.recalcNav(userId, LocalDate.now());
            channel.basicAck(deliveryTag, false);
        } catch (Exception e) {
            log.error("[SIGNAL_DLQ] 信号处理失败，拒绝并入死信队列: {}", e.getMessage());
            toDlq(message, e.getMessage());
            channel.basicNack(deliveryTag, false, false);
        }
    }
}
