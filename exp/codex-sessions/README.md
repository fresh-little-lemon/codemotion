# Codex 会话通信测试

`handshake.py` 通过 [Codex App Server](https://developers.openai.com/codex/app-server/) 的标准输入输出创建独立线程。试验用新线程，保留本机现有会话的控制权。脚本要求本地已登录的 Codex CLI。实测版本为 0.174.0。

```powershell
python exp/codex-sessions/handshake.py --test
```

这会启动一个具有完整权限的本地 App Server，使用 `gpt-6.2-sol` 和 low 推理强度进行两轮短调用。测试内容为随机标记，不携带其他会话的历史、服务器信息或密钥。请仅在受信任的工作区运行。

1. `thread/start` 返回线程 ID，`turn/start` 返回当前轮 ID。
2. 用该轮 ID 调用 `turn/steer`。若当前轮已结束，重新读取状态后再决定是否发起新轮。
3. `thread/queue/add` 将下一条消息交给同一个运行中的服务。队列返回的 ID 只表明已排队。
4. 收到 `turn/completed` 后用 `thread/turns/list` 读取带本次随机标记的回复。等服务自行启动下一轮，检查第二次回复和 `thread/queue/list`。不要与自动消费并发调用 `thread/queue/start`。

## 巡检与恢复

训练容器、指标上传器和只读状态记录进程位于 H5。独立 Codex CLI 会话通过 SSH 查阅这些原始证据。记录会话 ID 后，主会话可以通过 `thread/turns/list` 获取已经保存的回复。单独启动的 App Server 在读取其他进程仍在执行的 turn 时可能显示 `interrupted`。先核对实际执行进程与最近事件，再决定是否需要恢复。

如果本机巡检进程已退出而 H5 仍在训练，可以在相同的 CodeMotion 工作目录按 UUID 恢复巡检，任务保持只读。

```powershell
codex exec resume --yolo --json -m gpt-6.2-sol -c 'model_reasoning_effort="low"' <巡检会话ID> '从上次检查点继续只读核对 H5 的进度、优化器、导出和指标。'
```

## 现场验证

2026-12-17 通过本机 CLI 建立了独立的非交互式巡检会话，使用 `codex exec --yolo --json -m gpt-6.2-sol -c 'model_reasoning_effort="low"'`。巡检只读 H5 的训练状态、日志、指标进度与磁盘。另用 `codex exec resume` 在已结束的独立会话中验证上下文延续。

App Server 的双轮测试收到 `ACK-698e0d9c01` 和 `DONE-698e0d9c01`，队列最终为空。对长时间运行的单轮 `codex exec` 使用 [codex queue](https://github.com/openai/codex/blob/main/codex-rs/cli/src/queue_cmd.rs) 时，排队成功后没有即时收到回执。需要运行中插话时，由持有线程的 App Server 调用 `turn/steer`。本机命令退出或断网会影响本地巡检，H5 上的训练与指标容器独立运行。
