# v8e · 131,072 上下文的完整采集

复用 v8d 两份各 1,500 条的输入清单和原有分配顺序。更换任务 ID 前缀，启动全新会话。每台机器运行 256 个 Claude Code 任务，工具和渲染器沿用 `codemotion:v8c-fps`。模型为 DeepSeek V4.1 Flash 1214，引擎和客户端窗口 131,072，自动压缩窗口 100,000，最大输出 31,072，effort 为 ultracode。

在 `exp/v8e` 运行。首次在 H4 执行 `python3 -Bu start.py prepare`，只生成新清单。H4 用 `python3 -Bu start.py watch` 在共享盘本机压缩两台的抓包。两侧分别执行 `python3 -Bu start.py plan` 检查配置，再执行 `python3 -Bu start.py run`。每个角色保持单实例。启动器等待引擎和网关就绪并核对窗口和 HiCache。已有运行中的任务不得重复启动。

数据根目录为 `data/deepseek-v41-flash-1214/v8e/`。两台的运行日志和压缩日志分别为 `h4-run.log`、`h5-run.log`、`h4-watch.log`。每台的产物在 `{h4,h5}/claude_code/deepseek-v4.1-flash/`。

- `meta/manifest.jsonl`、`batch_log.jsonl` 和 `run/` 记录输入、输出、状态、尝试和本次配置。
- `workspace/` 包含原生会话和场景，`whitebox/` 保存交付视频。保留工作区，沿用移除可再安装 node_modules 的设置。
- `trace/` 和 `wire-store/` 共同保存请求日志和报文。关闭滚动丢弃，压缩器逐条提交，可用仓库内 v8c 的 wire.py 还原。抓包压缩时原始文件会在写入验证后清除，不要只复制其中一个目录。
- H4 的调度库在产物目录，H5 的调度库在 H5 本地 `~/.local/state/codemotion/v8e/h5/batch_state.sqlite3`，两边导出的人可读清单都在共享盘。恢复运行需保留调度库和同一份输入清单。

停批后使用 [训练索引说明](../v8d/TRAINING-INDEX.md) 中的工具，将批次改为 v8e。对帧数相同的记录，可继续执行 `python3 ../v8d/trace_view.py ../../data/deepseek-v41-flash-1214/v8e` 验证代理日志、请求 ID、报文索引、分块和 transcript，生成 `aligned-complete.jsonl` 与 `aligned-review.jsonl`。记录中的 incomplete_responses 表示传输未正常收尾的次数，已保留的中断报文也计入抓包。
