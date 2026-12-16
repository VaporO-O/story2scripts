# 用《低智商犯罪》评测剧情抽取与 Agent 路由

[返回项目首页](../README.md) · [样本和验收条件](../evals/datasets/v2/novel.json) · [统一入口](../src/story2script/evaluation/benchmark.py)

这组实验回答两个问题。给定一段动作描写，系统能恢复哪些剧情事件？给定相同的初稿和编辑要求，哪种路由策略能完成任务，花费了多少次请求？

## 复现离线基线

在仓库根目录用 Python 3.11 或更高版本运行。

```bash
pip install -e ".[dev]"
python -m story2script.evaluation benchmark --output evals/reports/novel-demo
```

默认完全离线。查看 `evals/reports/novel-demo.md` 获取汇总，逐题诊断在同名 JSON 的 `rows` 中。也可以使用等价的 `story2script-eval benchmark` 命令。CI 每次运行本地评测并上传报告。

| 分组 | 输入 | 离线结果 | 指标含义 |
| --- | --- | --- | --- |
| events/local | 14 个片段 | TP 4、FP 0、FN 6，micro-F1 0.5714 | 8 题完整匹配，漏报集中在省略和间接表达 |
| routing/single | 5 个编辑目标 | 5/5 | 强制单 Agent |
| routing/team | 同上 | 5/5 | 强制团队协作 |
| routing/auto | 同上 | 5/5 | 自动路由命中预标策略 5/5 |
| inspect/auto | 1 个只读问题 | 1/1 | 初稿不变且影响场景集合正确 |

这一版共 20 道题、30 次离线运行。执行成功与模型质量是两项不同指标。离线策略没有产生模型请求，无法据此推断哪种策略更省钱。样本来自同一部作品，包含相近片段及其改写，适合开发和回归检查。对外报告泛化结果前需要补充未参与调优的作品和独立标注。

## 数据来源与隔离

- 默认先读取本地 `examples/低智商犯罪.txt`，不存在时使用仓库原有的 `examples/低智商犯罪(example).txt`。可用 `--novel` 指定这两个版本之一。忽略目录和换行差异，按第一章正文起点截取相同长度后核对 SHA-256。版本不符会在实验前停止。
- [标注文件](../evals/datasets/v2/novel.json)的 `start`、`end` 是正文内 Unicode 字符偏移，左闭右开。9 道抽取题直接切取或拼接原文动作，另外 5 道含 `adaptation`，用于控制指代、歧义、否定和动作顺序。标注属于本项目的初版参考答案，尚未做多人一致性校验。
- 路由实验从第二、三章选取交接文件袋、查看材料、核对照片的情节，固定为三场测试剧本。动作和对白经过简化，不代表小说原话。各策略从同一剧本的深拷贝起步，模型只能看到任务需要的输入，不能看到预期事件、策略或验收标签。
- 一道抽取题只评给定片段内已发生的事件。歧义题可不输出明确事件。只读题仅运行自动路由，单列成本与结果。编辑题才比较三种策略，防止只读任务稀释平均开销。

## 配置真实模型

按 [README 中的 AI 配置](../README.md#ai-模式)设置 `AI_BASE_URL`、`AI_API_KEY`、`AI_MODEL`。开启 AI 模式会把选定的小说片段或改编剧本发送给配置的服务商，可能计费。建议先预览，再运行一题。以下示例均可直接在 PowerShell 中使用。

```bash
python -m story2script.evaluation benchmark --mode ai --dry-run
python -m story2script.evaluation benchmark --mode ai --suite events --case folder --max-calls 2 --output evals/reports/folder-ai
python -m story2script.evaluation benchmark --mode ai --suite events --repeats 3 --max-calls 4 --output evals/reports/events-ai
python -m story2script.evaluation benchmark --mode ai --suite routing --repeats 3 --max-calls 24 --max-tokens 60000 --timeout 600 --output evals/reports/routes-ai
```

- `--dry-run` 只列计划，不需要密钥。AI 模式一次完整重复计划为 58 组，其中 14 组纯规则抽取和 1 组只读检查不需要模型。请求数上限是保守估计。
- 每个「案例 × 策略 × 重复」独立使用预算。默认每组最多 24 次请求，`--timeout` 单位为秒。`--price-per-million` 可填统一的每百万 Token 预算单价，此时输出估算费用。实际输入和输出费率可能不同，未提供单价时金额为空。缺失服务商用量时会做保守估算，记录在 `estimated_calls`。
- 可重复传 `--case`。用 `--suite events --variants local,hybrid` 或 `--suite routing --variants single,auto` 选对照组。离线模式不运行需要模型的抽取方法。路由实验固定本地抽取，单独控制执行策略这一变量。
- 默认按种子 42 打乱同一道题的策略顺序。AI 模式禁用响应缓存，通用温度设为 0.3，事件抽取请求设为 0，部分推理模型由服务端控制温度。种子只控制实验顺序。
- 每组完成后原子保存 JSON。中断后使用相同命令加 `--resume`。校验 Git 提交、实验顺序、样本、提示词、模型和预算配置，已记录的失败也不会自动重试。重新实验请用不同输出前缀。报告可能含预测实体和模型信息，默认由 Git 忽略。

## 评分协议

### 事件抽取

`local` 使用本地规则。`llm` 单独请求模型返回结构化事件及引文。`hybrid` 先运行本地规则，再对未解决的候选动作调用模型并校验。三组共用[事件评分器](../src/story2script/evaluation/event_benchmark.py)。

按事件类型、人物方向、物品、地点、秘密及关系等必要参数精确比对。引用必须为片段中非空的连续子串，这项检查只能验证引文存在。按重复次数一一匹配，重复预测会产生误报。micro-F1 按全部样本累计 TP、FP、FN，再计算 2TP / (2TP + FP + FN)。整题通过还要求顺序正确。空答案且无事件的题可通过整题检查，不能增加 TP。按标签的得分、引用命中率、负例误报率与未解决数量可在 JSON 中查询。

### 动态路由与独立验收

执行端实际调用 `run_task`，统一目标和审校阈值（默认 8.0）。[独立验收器](../src/story2script/evaluation/independent_verifier.py) 不调用 Agent 的目标解析器和 Verifier，也不采信执行端评分。它根据固定标注重新校验 Schema、元数据、场景顺序和保护范围，检查人物、原始动作和时间线，从最终稿重新执行本地因果推演。

- 镜头任务需要新增可识别的镜头提示，纯镜头任务的正文必须不变。
- 加强冲突任务要求冲突字段变化且出现新动作。保留动作按原文逐项检查，同义改写也可能被拒绝。它是结构性检查，未衡量艺术质量。
- 只读分析要求候选稿与原稿一致，且返回的受影响场景集合与标注完全相同。
- `contract_pass_rate` 单独反映独立验收。`pass_rate` 要求系统声明完成且独立验收通过。`false_completion_rate` 以声明完成次数为分母。`route_accuracy` 衡量自动选择是否符合预标的策略，不能证明该策略成本最优。抽取任务单独记录每种策略的精确匹配和失败情况。
- 失败和预算耗尽都保留在尝试次数与资源消耗中。单位成功成本为总估算费用除以通过次数，没有成功时留空。延迟包含执行和验收。JSON 记录工具名序列、策略选择、失败项、调用数和 Token。

## CI 与返回码

```bash
python -m story2script.evaluation benchmark --min-f1 0.55 --min-route-accuracy 1 --min-pass-rate 1
```

阈值针对这套离线回归样本。三项依次检查所选事件组的 micro-F1、自动编辑路由命中率、各编辑策略通过率。返回码非零表示配置异常、模型运行错误、服务降级、预算耗尽或所设门槛未通过。没有配置阈值时，单个预测错误只计入结果。
