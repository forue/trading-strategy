package com.rotation.fund.config;

import org.springframework.amqp.core.Queue;
import org.springframework.amqp.core.QueueBuilder;
import org.springframework.amqp.core.TopicExchange;
import org.springframework.amqp.rabbit.config.SimpleRabbitListenerContainerFactory;
import org.springframework.amqp.rabbit.connection.ConnectionFactory;
import org.springframework.amqp.core.AcknowledgeMode;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * 信号消费的死信队列与手动 ACK 配置（S7/H4）。
 *
 * 业务队列 fund.signal.queue 由 SignalConsumer 的 @QueueBinding 声明（保持原有行为）。
 * 本类额外声明死信交换机与队列；消费失败时由 SignalConsumer 通过 RabbitTemplate
 * 显式把失败消息发布到 DLQ，再 ACK 原消息——不依赖 broker 的 x-dead-letter 参数，
 * 避免 @Queue 注解与 Queue Bean 声明冲突。
 */
@Configuration
public class RabbitDlqConfig {

    public static final String DLX = "rotation.dlx";
    public static final String DLQ = "fund.signal.dlq";

    @Bean
    public TopicExchange deadLetterExchange() {
        return new TopicExchange(DLX, true, false);
    }

    @Bean
    public Queue fundSignalDlq() {
        return QueueBuilder.durable(DLQ).build();
    }

    @Bean
    public org.springframework.amqp.core.Binding fundSignalDlqBinding(
            TopicExchange deadLetterExchange, Queue fundSignalDlq) {
        return org.springframework.amqp.core.BindingBuilder
                .bind(fundSignalDlq).to(deadLetterExchange).with(DLQ);
    }

    /** 手动 ACK 的监听器工厂：异常由 consumer 自行处理并进 DLQ */
    @Bean
    public SimpleRabbitListenerContainerFactory rabbitListenerContainerFactory(ConnectionFactory connectionFactory) {
        SimpleRabbitListenerContainerFactory factory = new SimpleRabbitListenerContainerFactory();
        factory.setConnectionFactory(connectionFactory);
        factory.setAcknowledgeMode(AcknowledgeMode.MANUAL);
        factory.setPrefetchCount(1);
        factory.setDefaultRequeueRejected(false);
        return factory;
    }
}
