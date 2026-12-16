# 用 DeepSeek 1214 复核自身的调度实验

H4 的服务同时处理白模工作流和调度研究。调度研究用独立任务 ID，原片、白模任务提示词、调试日志和凭据均不参与复核。参考 [RSInfer](https://github.com/open-agent-infra/RSInfer) 的做法，把常驻模型、候选方案的生成和实际切换分开。这里能在线更换的部分限于预填充调度的四个参数。通用代码更新仍需开发、测试和受控切换。

## 工作方式

1. DeepInfer 仓库的 `exp/agent-v8f` 先运行 192 个独立提案和 64 个评审角色，最多 32 个同时推理。共收到 110 种策略。候选必须符合调度器参数约束。禁网环境的模拟用于筛选，线上时段才用于比较真实吞吐和响应。
2. 真实实验中，预填充调度候选按时间自动恢复。两项候选触发延迟回退。候选 5336 完成整个时段，平均 decode 比前后两个对照的均值高 4.09%，实算 prefill 低 2.02%，成片 19 条，对照分别 23 和 17 条。
3. `feedback.py` 从已完成的观测里只挑选数值。CodeMotion 的 `review.py` 在隔离容器中启动 Claude Code 2.1.310。只开放原生 [Agent 工具](https://code.claude.com/docs/en/sub-agents)，主智能体派出三个不同的子智能体，检查吞吐、尾延迟和实验方法。每个子智能体读取相同的数值报告，没有其他工具。全部通过 H4 上的本地 DeepSeek 服务推理。
4. 主智能体可以保留 4120 或建议一个尚未上机、已经过复核的策略。`decision.json` 只包含结果、四位整数及已完成的角色。命令执行、引擎目录和更新接口不对模型开放。

## 验收

北京时间 2026-12-17 03:36:55 启动 `live01`，耗时 159.45 秒。5 次模型请求全部完成。主智能体发出 3 次并行 Agent 调用，收到 3 个独立会话的结果后建议保持 4120。实测候选与原控制窗口的视频、GPU 缓存占用均有差异。复核意见与人工判断一致。

本次独立任务在 `data/deepseek-v41-flash-1214/v8f/review/live01/` 下保存。可查看 `measurements.json`、`decision.json`、`home/.claude/projects`、`trace/live01/log/claude.jsonl` 和 `wire-store/live01.sqlite`。同一份报文交给 [轨迹导出器](../../src/codemotion/trajectory/README.md) 后，主会话保留一次分派和一次综合回复，三个子会话各一条。导出审阅件在该任务自己的 `ms-swift-sft/raw` 下。该实验独立于生产数据。

## 运行命令

在 H4 的 `/data/data1/lwm_workspace/gsy` 下，先做本地协议检查。测试容器使用原生 Claude Code，SSE 由本机测试服务返回，完全不占用模型。

```bash
PYTHONPATH=codemotion/src:codemotion/env/trajectory python3 -B codemotion/exp/v8f/test_review.py --run my-offline-review
```

若要重新收集意见，在单独的实验窗口使用新名称。当前服务应为 H4 的 1214，端口 18105。上游数值来源与下游模型调用均在服务器本地。

```bash
set -o pipefail
python3 -B deepseek-infra-opt/exp/agent-v8f/feedback.py |
  python3 -Bu codemotion/exp/v8f/review.py --run my-live-review --live
```
