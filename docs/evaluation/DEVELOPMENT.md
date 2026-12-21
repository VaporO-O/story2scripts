# 回归测试与盲评

[项目首页](../../README.md) · [《低智商犯罪》Benchmark](BENCHMARK.md) · [历史评测与勘误](AI_EVALUATION_REPORT.md)

## 本地检查

先安装开发依赖 `python -m pip install -e ".[dev]"`。在仓库根目录执行下列命令。

```bash
python -m pytest
python -m ruff check .
python -m compileall -q src tests
node --test tests/chapter_parser.test.cjs
```

前端检查使用 Node.js，CI 使用 Node.js 22 并对工作台的全部 JavaScript 文件执行语法检查。

建议从 Git 仓库运行测试，评测检查点合并会核对当前提交。未提供完整版小说或 Redis 测试服务时，对应的集成用例会跳过，可用 `python -m pytest -rs` 查看原因。[离线评测](BENCHMARK.md#复现离线基线)只需要仓库中的节选。

CI 直接运行 `pytest`。跨测试复用时，`tests/` 目录内采用顶层导入，例如 `from test_ai_converter import scene_dict`，避免因启动方式不同造成导入错误。

## 转换与审校回归

固定管线、单 Agent 与团队使用相同的合成样本。`dev` 与 `holdout` 共 10 条，覆盖场景边界、人物、对白归属、Schema、一致性探针和工具行为。下面的 Bash 命令运行离线基线并检查回归。

```bash
story2script-eval run \
  --dataset evals/datasets/v1/dev.json \
  --dataset evals/datasets/v1/holdout.json \
  --baseline evals/baselines/demo-v1.json \
  --report-prefix demo-v1 \
  --fail-on-regression
```

也可用 `python -m story2script.evaluation` 代替 `story2script-eval`。报告输出到 `evals/reports/`。离线结果用于验证本地规则和编排，AI 结果应单独比较。评测器会对 Agent 返回的剧本重新进行全量审校，计入用量与耗时。

## 真实模型与断点续跑

先[配置模型](../guides/WORKBENCH.md#ai-模式)。AI 对照默认关闭响应缓存，以下单价为示例，请按服务商价格替换。实验会请求模型并产生费用。检查点可能含源文本和候选剧本，请留在受控环境内。

```bash
story2script-eval run \
  --dataset evals/datasets/v1/dev.json \
  --dataset evals/datasets/v1/holdout.json \
  --mode ai \
  --temperature 0.3 \
  --repeats 3 \
  --input-cost-per-million 1.00 \
  --output-cost-per-million 2.00 \
  --write-blind-review \
  --checkpoint evals/reports/ai-comparison.checkpoint.json \
  --report-prefix ai-comparison
```

中断后以完全相同的参数追加 `--resume`。数据集、模型、提示词指纹、采样次数或运行参数不一致时会拒绝恢复。当前检查点使用 v2 格式，旧格式需另选路径重新运行。

## 分片与合并

按 case 并行运行时，每个进程使用独立的检查点和报告前缀，保持模型、提示词、预算和并发配置一致。以下以保留集中的一个 case 为例。

```bash
story2script-eval run \
  --dataset evals/datasets/v1/holdout.json \
  --mode ai --repeats 3 --case library_clock \
  --checkpoint evals/reports/holdout-library_clock.checkpoint.json \
  --report-prefix holdout-library_clock
```

对其他四个 case 分别替换名称与路径。完成后统一生成盲评材料。合并器会核对提交版本、数据指纹、模型与提示词，拒绝缺失、重复或配置不一致的分片。

```bash
story2script-eval merge-checkpoints \
  --dataset evals/datasets/v1/holdout.json \
  --checkpoint evals/reports/holdout-library_clock.checkpoint.json \
  --checkpoint evals/reports/holdout-seed_vault.checkpoint.json \
  --checkpoint evals/reports/holdout-bridge_camera.checkpoint.json \
  --checkpoint evals/reports/holdout-school_broadcast.checkpoint.json \
  --checkpoint evals/reports/holdout-mountain_weather.checkpoint.json \
  --report-prefix ai-holdout-v1 \
  --write-blind-review
```

并发负载会影响延迟，请记录进程数和 `AI_MAX_CONCURRENCY`，将同等负载下的延迟进行比较。

## 盲评汇总

评审者只接收随机隐藏来源的 `*-blind-review.json` 和可填写的 `*-blind-responses.json`。评审者提交 A、B 或 TIE 后，由持有独立密钥的一方汇总。以下使用单次运行的 `ai-comparison` 文件前缀。

```bash
story2script-eval score-pairwise \
  --responses evals/reports/ai-comparison-blind-responses.json \
  --key evals/reports/ai-comparison-blind-key.json \
  --output evals/reports/ai-comparison-preference.json
```

其他资料见[对白与检索评测](QUALITY_AND_RAG_REPORT.md)和[参考项目分析](../archive/REFERENCE_PROJECT_REVIEW.md)。
