package com.rotation.fund.consumer;

import com.rabbitmq.client.Channel;
import com.rotation.fund.service.AccountNavService;
import com.rotation.fund.service.PositionService;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.core.MessageProperties;
import org.springframework.amqp.rabbit.core.RabbitTemplate;

import java.math.BigDecimal;
import java.nio.charset.StandardCharsets;
import java.time.LocalDate;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.never;

@ExtendWith(MockitoExtension.class)
class SignalConsumerTest {

    @Mock PositionService positionService;
    @Mock AccountNavService accountNavService;
    @Mock RabbitTemplate rabbitTemplate;
    @Mock Channel channel;

    private Message message(String json) {
        MessageProperties props = new MessageProperties();
        props.setDeliveryTag(1L);
        return new Message(json.getBytes(StandardCharsets.UTF_8), props);
    }

    @Test
    void handleSignal_usesUserIdAndEtfCodeFromPayload() throws Exception {
        SignalConsumer consumer = new SignalConsumer(positionService, accountNavService, rabbitTemplate);
        String json = "{\"strategy_type\":\"AGGRESSIVE\",\"user_id\":7,\"signals\":["
                + "{\"direction\":\"BUY\",\"sector_code\":\"SW801780\",\"sector_name\":\"银行\","
                + "\"etf_code\":\"512800\",\"position_ratio\":0.5,\"current_price\":10}]}";

        consumer.handleSignal(message(json), channel);

        verify(positionService).openPosition(eq(7L), eq("AGGRESSIVE"), eq("SW801780"), eq("银行"),
                eq("512800"), eq(new BigDecimal("0.5")), eq(new BigDecimal("10")));
        verify(accountNavService).recalcNav(eq(7L), any(LocalDate.class));
        verify(channel).basicAck(eq(1L), eq(false));
    }

    @Test
    void handleSignal_rejectsMessageWithoutUserId() throws Exception {
        SignalConsumer consumer = new SignalConsumer(positionService, accountNavService, rabbitTemplate);
        String json = "{\"strategy_type\":\"AGGRESSIVE\",\"signals\":[]}";

        consumer.handleSignal(message(json), channel);

        // 缺 user_id 必须 NACK 进死信队列，不能静默归到管理员账号
        verify(channel).basicNack(eq(1L), eq(false), eq(false));
        verify(channel, never()).basicAck(any(Long.class), any(Boolean.class));
        verify(positionService, never()).openPosition(any(), any(), any(), any(), any(), any(), any());
    }
}
