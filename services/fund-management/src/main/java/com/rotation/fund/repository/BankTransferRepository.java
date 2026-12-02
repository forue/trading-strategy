package com.rotation.fund.repository;

import com.rotation.fund.entity.BankTransfer;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;
import org.springframework.data.repository.query.Param;
import java.math.BigDecimal;
import java.time.LocalDate;
import java.util.List;
import java.util.Optional;

public interface BankTransferRepository extends JpaRepository<BankTransfer, Long> {
    List<BankTransfer> findByUserIdAndTransferDateBetweenOrderByTransferDateDesc(Long userId, LocalDate start, LocalDate end);
    List<BankTransfer> findByUserIdOrderByTransferDateDesc(Long userId);
    List<BankTransfer> findByUserIdAndTransferDate(Long userId, LocalDate date);
    Optional<BankTransfer> findByUserIdAndIdempotencyKey(Long userId, String idempotencyKey);

    /** 净入金聚合查询（M15）：一次 SQL 求和，避免把全部流水加载到内存 */
    @Query("SELECT COALESCE(SUM(CASE WHEN t.direction='DEPOSIT' THEN t.amount ELSE -t.amount END),0) " +
           "FROM BankTransfer t WHERE t.userId = :userId")
    BigDecimal sumNetDeposit(@Param("userId") Long userId);
}
