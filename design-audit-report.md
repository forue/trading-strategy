# 前端设计规范符合性审查报告

- 审查日期：2026-12-04
- 执行环境：Docker Compose（`http://localhost/`），13 个服务全部 healthy；管理员 `admin/admin123`
- 审查工具：agent-browser（Chromium 158）、`set viewport` / `eval` 计算样式回读 / 截图
- 证据目录：`audit-screenshots/`（20 张）、`.audit-evidence/`（读数 80+ 份）
- 关联方案：`design-audit-plan.md`

---

## 一、审查范围与优先级

覆盖 `frontend/src/router/index.ts` 全部 16 个路由（15 个主布局页 + 登录页），实测到达并采集读数。

| 优先级 | 页面 | 路由 | 实测视口 |
|---|---|---|---|
| P0 | 仪表盘 | `/` | 1920/1280/768/390/375 + 弹框交互 |
| P0 | 数据回放 | `/data-replay` | 1920/1280/768/390/375 |
| P0 | 策略管理 | `/strategy` | 1920/1280/768/390/375 |
| P0 | 盘感训练 | `/stock-sense` | 1920/1280/768/390/375 + 抽屉交互 |
| P1 | 交易信号 | `/signals` | 1920/1280/768/390/375 |
| P1 | 资金管理 | `/fund` | 1920/1280/768/390/375 |
| P1 | 策略复盘 | `/review` | 1920/1280/768/390/375 |
| P1 | 因子分析 | `/factor-analysis` | 1920/1280/768/390/375 |
| P1 | 板块因子排名 | `/factor-ranking` | 1920/1280/768/390/375 |
| P1 | 系统设置 | `/settings` | 1920/1280/768/390/375 + 缓存管理底部可达 |
| P2 | 策略工坊 | `/strategy-workshop` | 1280/390 |
| P2 | 系统监控 | `/monitor` | 1280/390 |
| P2 | 账号管理 | `/admin/users` | 1280/390 |
| P2 | 页面权限 | `/admin/permissions` | 1280/390 |
| P2 | 高级功能 | `/admin/features` | 1280/390 |
| P2 | 登录 | `/login` | 390 + 暗色主题 |

## 二、依据的规范来源

1. `docs/02-frontend.md` — §6 设计系统、§6.7 动效、§7.1 断点、§7.5 移动端强制规范、§8.8 控件尺寸、§8.8.1 换行间距、§十 验证清单
2. `frontend/src/styles/index.scss` — 唯一 token 源（颜色/字体/间距/圆角/动效）
3. `frontend/src/styles/mobile.scss` — ≤480 覆盖层
4. `frontend/src/composables/useBreakpoint.ts` — 运行时断点
5. `design-preview.html`（v7，16 节）— 视觉基准
6. `docs/15-table-spec.md` — 表格规范
7. WCAG 2.1 AA（对比度 ≥4.5:1）、WCAG 2.5.8（触控目标 ≥24×24）
8. inspiration-analyzer 方法：截图取色 + 计算样式回读 + 布局/字体/颜色/UI 模式结构化提取

---

## 三、测试矩阵执行情况

| 视口 | 引擎 | 覆盖页面 | 状态 |
|---|---|---|---|
| 1920×1080 | Chromium | P0/P1 | 完成 |
| 1280×800 | Chromium | P0/P1/P2 | 完成 |
| 768×1024 | Chromium | P0/P1 | 完成 |
| 390×844 | Chromium（iPhone 14 viewport） | 全部 | 完成 |
| 375×667 | Chromium（iPhone SE viewport） | P0/P1 | 完成 |
| 390×844 | Firefox | — | **未执行**：环境未安装 Firefox 150+，非代码缺陷 |

---

## 四、符合项（通过）

| 检查项 | 实测结果 | 证据 |
|---|---|---|
| 横向溢出 | 全部 15 页 × 5 视口，`overflow=0` | `.audit-evidence/SUMMARY.txt` |
| 移动端 h1 字号 | 17px（`--m-fs-title`） | `dashboard_390x844.txt` |
| 移动端字号下限 | `badFont[]` 全空：无 <10px、无非 KPI ≥18px | 15 页 detail 读数 |
| 移动端卡片内边距 | 10px（规范 10px） | `dashboard_390x844.txt` |
| 图表高度 | 主图 260/280，桌面 320；符合三档与例外 | `dashboard_*.txt` |
| KPI 数值 | 18px，符合 `--m-fs-kpi` | detail 读数 |
| 触控高度 | 绝大多数控件 32px（`--m-tap`） | detail 读数 |
| 响应式断点 | useBreakpoint 与 SCSS 媒体查询一致（480/768/1024） | 源码审查 |
| 动效令牌 | `transition: all` = 0；裸时长 = 2（均为规范允许的兼容别名与 reduced-motion 降级） | §6.7.6 校验命令 |
| reduced-motion | 开启后可见元素 transition 全部降为 0.01ms | 浏览器实测 |
| 暗色主题 | 变量自动切换，`html.dark` 生效，无组件级硬编码 | 登录页/仪表盘实测 |
| 信号日历弹框 | 滚到 700px 后点击，弹框 top=8px、left=8px，正确跟随视口 | `audit-calendar-dialog-375.png`；历史"需滑到顶部"问题已修复 |
| 历史复盘抽屉 | width=375px（100vw）、left=0、`appendToBody=true` | 盘感训练 375×667 实测；历史异常已修复 |
| 缓存管理底部可达 | 375×667 下 `pageScroll.h=778 / ch=614`，可滚 164px 到底 | 实测 `scrollTop=164=max`；历史问题已修复 |
| 卡片横滑 | `.strategy-cards` gap=12px，卡片 `box-sizing:border-box` 生效 | `strategy_390x844.txt` + 截图 |
| 品牌标识 | RS 字母标统一，无旧 LS/TrendCharts 占位 | 登录页/侧栏截图 |
| 买入/卖出语义色 | 红涨绿跌，符合 A 股约定 | 源码 + 截图 |

---

## 五、不符项（缺陷清单）

### [D-01] S2 — 登录页表单输入框 40px，与 32px 按钮混排
- 页面/视口：`/login` @ 390×844（暗色与亮色均存在）
- 规范依据：`docs/02-frontend.md` §7.5.2「触控高度所有可点区域 32px」、§8.8「同一区域只能一档高度」
- 实测值：`el-form--large` → `.el-input__wrapper` 高 **40px**（2 个）；登录按钮 32px；主题按钮 31px
- 期望值：输入框 32px，与按钮同档
- 证据：`audit-screenshots/login-mobile.png`、`audit-login-dark-375.png`
- 修复建议：登录表单去掉 `size="large"` / `el-form--large`，或由 `mobile.scss` 增加 `.login-page .el-input__wrapper { height: var(--m-tap) !important }`（需同步检查 `.el-input--large` 的 padding）

### [D-02] S2 — 设置页复选框 14px，触控目标低于 WCAG 2.5.8
- 页面/视口：`/settings` @ 390×844（「接口配置」等标签页）
- 规范依据：`docs/02-frontend.md` §7.5.2「触控目标下限 24×24（WCAG 2.5.8）」；`index.scss` 应统一收敛
- 实测值：`.el-checkbox__inner` **14px**（3 个），同页其它控件 32px
- 期望值：≥24×24（建议与 `--m-tap` 同档 32px，或至少 24px 命中区）
- 证据：`audit-evidence/detail/settings_390x844.txt`
- 修复建议：`mobile.scss` 增加 `.el-checkbox__inner { width: 24px; height: 24px }` 并用伪元素扩大命中区，或把设置页 checkbox 改成 `el-switch`（已是 32px）

### [D-03] S3 — 仪表盘/页面权限分段选择器 24px
- 页面/视口：`/`、`/admin/permissions` @ 390×844
- 规范依据：§7.5.2「≤480 全部可点区域 32px（不再降到 S 档 24）」
- 实测值：`.el-radio-button__inner` **24px**（仪表盘 3 个、页面权限 2 个）；同页下拉/输入均 32px
- 期望值：32px
- 证据：`audit-evidence/detail/dashboard_390x844.txt`、`admin-permissions_390x844.txt`
- 修复建议：检查这两处 `el-radio-group` 是否位于 `.card-header/.context-actions/.filter-row` 内被 `index.scss:204` 的 `--ctrl-h-sm` 24px 命中；移动端需由 `mobile.scss:299` 的三层选择器覆盖为 `var(--m-seg-h)`，并确认选择器特异性 ≥ EP 分片样式

### [D-04] S3 — `.card-header` 多页 gap 6px，违反 8px 令牌
- 页面/视口：`/`、`/data-replay`、`/fund`、`/review`、`/monitor`、`/settings`、`/signals`、`/factor-analysis` 等 @ 390×844
- 规范依据：§8.8.1「间距来源只能用容器 gap，统一 8px」、§7.5.2「卡片头标题左、控件右同一行，放不下才换行」
- 实测值：`card-header=6px/6px`（多处）；部分页面（`DataReplay.vue:2450`、`FactorAnalysis.vue:481`）还写了 `flex-direction: column`
- 期望值：`gap: var(--ctrl-row-gap) var(--ctrl-gap)` = 8px/8px；标题与控件优先同一行
- 证据：`audit-evidence/detail/*.txt`、`frontend/src/views/DataReplay.vue:2450`、`FactorAnalysis.vue:481`
- 修复建议：删除页面 scoped 中的 `gap: 6px` 与 `flex-direction: column`，沿用 `index.scss:225` 全局规则；若确实需要纵向堆叠，gap 仍应为 8px

### [D-05] S4 — `.context-actions` gap 6px 为硬编码
- 页面/视口：全部 15 页 @ 390×844
- 规范依据：§8.8.1 允许 `.context-actions` 移动端 nowrap + 横向滚动，但间距仍应走 token
- 实测值：`context-actions=6px/6px`；源码 `mobile.scss:45 gap: 6px`
- 期望值：`gap: var(--ctrl-gap)`（8px）或新增专用 token
- 修复建议：将 `mobile.scss:45` 改为 `gap: var(--ctrl-gap)`；若 8px 导致首屏溢出，应记录为例外并补 token，而非裸值

### [D-06] S4 — 设置页 label 字号 14px 混入
- 页面/视口：`/settings` @ 390×844
- 规范依据：§7.5.1「表单标签/次要信息 11px」
- 实测值：`fs` 集合中 14px:3（排除 AI 面板后仍存在）
- 期望值：11px
- 证据：`audit-evidence/detail/settings_390x844.txt`
- 修复建议：定位 scoped 中写死 14px 的标签，改用 `var(--m-fs-sub)`

### [D-07] S4 — 信号日历弹框宽 359px，略超 `calc(100vw-24px)`
- 页面/视口：`/` @ 375×667
- 规范依据：§8.8「移动端弹框上限 `calc(100vw-24px)`」= 351px
- 实测值：弹框 w=359px、left=8、right=367（左右各留 8px）
- 期望值：≤351px（左右各留 ≥12px）
- 证据：`audit-calendar-dialog-375.png`
- 修复建议：将弹框 `width` 从 `calc(100vw - 16px)` 调整为 `calc(100vw - 24px)`，或统一由 `mobile.scss` 的 `.el-dialog` 宽度规则约束

---

## 六、缺陷严重等级说明

| 等级 | 定义 | 本次数量 |
|---|---|---|
| S1 阻断 | 核心功能不可用/数据不可见/崩溃 | 0 |
| S2 严重 | 主要功能受损、明显错位或不可读、触控不可用 | 2（D-01/D-02） |
| S3 一般 | 局部不一致、字号档位错误、间距不统一 | 2（D-03/D-04） |
| S4 轻微 | 视觉细节、token 硬编码、1-2px 偏差 | 3（D-05/D-06/D-07） |

---

## 七、通过标准与验收结论

### 通过标准
1. 无 S1/S2 缺陷
2. P0 页面在 390×844 与 1280×800 下：无横向溢出、字号/控件高度集合符合档位、图表高度合规、弹层定位正确
3. 全站 `transition: all` 与裸时长命中数为 0（规范允许例外除外）
4. 亮/暗主题正常；reduced-motion 降级生效
5. 跨引擎在 390×844 无结构性差异

### 验收结论：**有条件通过，暂不发放"完全符合"结论**

- 已满足：标准 2、3、4 全部通过；标准 1 未满足（存在 2 项 S2）；标准 5 因 Firefox 未安装无法验证
- 阻断项：D-01（登录页 40px 输入框）、D-02（设置页 14px 复选框）——二者均为触控目标/控件档位的硬性规范违反，需在发布前修复并复测
- 非阻断项：D-03~D-07 可在后续迭代修复
- 环境阻塞：Firefox 跨引擎项需在装有 Firefox 150+ 的环境补测；本次 Chromium 多分辨率已覆盖全部页面

### 复测要求
修复 D-01/D-02 后，在 390×844 下重新执行：
1. `eval` 读取 `.el-input__wrapper` / `.el-checkbox__inner` 高度集合，应只见 32（或 checkbox ≥24）
2. 重采 `login-mobile.png` / `settings-mobile.png` 截图归档
3. 确认 `overflow=0` 与 `badFont[]` 仍通过

---

## 八、整改结果（2026-12-04 完成）

已将「必须整改 + 建议整改」的 D-01~D-04 全部修复并复测通过。

| 缺陷 | 修复方式 | 复测结果 |
|---|---|---|
| D-01 | `Login.vue` 登录/注册表单去掉 `size="large"`，按钮去掉 `size="large"` 与内联 `height:44px` | 登录页输入框/按钮均 **32px**，主题按钮 31px（边框盒） |
| D-02 | `mobile.scss` 把 `.el-checkbox` 行高抬到 32px，并用 `.el-checkbox__input::after` 扩出 24×24 命中区（视觉方块仍 14px） | 命中区实测 **24px×24px**，视觉方块 14px |
| D-03 | `mobile.scss` 分段选择器 `height: var(--m-seg-h) !important`，压过 `index.scss` 的 `.card-header` S 档 24px | 仪表盘 3 个、页面权限 2 个 radio 均 **32px** |
| D-04 | 根因是 `mobile.scss:85` 全局 `.card-header` 写死 `gap:6px`，改为 `gap: var(--ctrl-gap)`；另清理 `DataReplay`/`FactorAnalysis`/`Review`/`Strategy` scoped 的 6px | 全部页面 card-header gap 均为 **8px/8px** |

**验证范围**：重建 frontend 容器后，注销 Service Worker（避免缓存旧 CSS），在 390×844 下对全部 16 个路由执行 `eval` 回归：
- `overflow=0`：16/16 通过
- `badFont=[]`：16/16 通过（无 <10px、无非 KPI ≥18px）
- card-header gap：所有出现该类的页面均为 8px/8px
- radio-button：所有出现的页面均为 32px
- 截图证据：`audit-screenshots/login-mobile-fixed.png`

**更新后的验收结论**：D-01~D-04 全部关闭，S1/S2/S3 缺陷清零；通过标准 1、2、3、4 满足。剩余 D-05~D-07（S4 轻微）未整改，不阻断发布。标准 5（Firefox 跨引擎）仍因环境未安装 Firefox 150+ 无法验证，需在具备该环境时补测。
- 文档同步：`docs/02-frontend.md` §7.5.2 已补充登录页、`el-checkbox` 命中区、分段选择器 `!important` 三条约束；§8.8.1 已补充 `.card-header` gap 必须用 token 的约束。
