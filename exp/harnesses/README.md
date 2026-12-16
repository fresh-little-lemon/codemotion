# CodeMotion 多客户端白模实验

每个 `run.py` 进程只处理一段完整原片，保留工作区、模型报文和原生会话。生产批次的调度、调参和镜像不受影响。命令都在 H4 的 `/data/data1/lwm_workspace/gsy/codemotion/exp/harnesses` 运行。

## 运行

镜像继承 `codemotion:v8c-fps`。只需在 H4 首次构建或升级版本时执行 `bash build.sh`。构建会从公开 npm 仓库获取 CLI，镜像和构建日志都留在 H4。`check_env.py` 检查只读原片、技能、FFmpeg、预检程序、网络和 SwiftShader。`offline` 使用一个本地 HTTP 400 测试端点核验原生配置、失败记录和会话。上述两项均不向模型发请求。

```bash
for cli in codex opencode dsh; do
    python3 -Bu check_env.py "$cli" --run env-demo
    python3 -Bu run.py "$cli" --run offline-demo --mode offline
    python3 -Bu test_limits.py "$cli" --run pressure-demo
done
python3 -B verify.py offline-demo
python3 -Bu test_opencode.py --run skill-demo
```

`probe` 要求真实模型加载技能、从原片提取并查看首帧、写下视频信息。`whitebox` 使用 v8c 原版任务正文，仅调整技能路径及输出路径。默认取 `v8d/h4/items.jsonl` 第 1 行，用 `--items` 和从 1 开始的 `--row` 选择其他完整原片。对照时给三种客户端传同一行和同一批次名。每个批次内同一客户端和原片只允许新建一次。

```bash
python3 -Bu run.py codex --run probe-demo --mode probe --row 1
python3 -Bu run.py codex --run scene-demo --mode whitebox --row 1
python3 -B verify.py scene-demo --video
```

如果失败时已绑定原生会话，给原命令加 `--resume` 恢复。脚本检查同一原片、同一窗口、同一会话，使用原镜像 ID，追加轨迹和报文。新镜像不会替换在途任务的依赖。验证未通过时的继续操作使用同一会话。每个进程独占自己的输出目录，不做批量调度。

## 原生行为和差异

| 客户端 | 目标和技能 | 协议及会话 |
|---|---|---|
| Codex 0.178.0 | [App Server](https://developers.openai.com/codex/app-server) 的 `thread/goal/set` 启动原生目标，`.agents/skills` | Responses，`.codex/sessions/**/rollout-*.jsonl` |
| OpenCode 1.19.6 | `opencode run --format json --thinking --auto`，`.config/opencode/skills`。该版 run 无持久目标开关，外部交付检查失败时按 `--session` 续跑 | Chat Completions，`.local/share/opencode/opencode.db`，保留同目录数据库附属文件 |
| dsh 0.3.0-rc.3 | [完整 SDK](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/sdk/server/README.md) 的 `session/query` 执行 `/goal`，等待 `session.query.completed`，`.dsh/skills` | Messages，`.dsh/sessions/*/<id>/session.v4.jsonl.zstd`，读取所有 zstd 帧 |

三种客户端使用同一模型 `deepseek-v4.1-flash`，H4 网关在 `127.0.0.1:18105`。默认窗口 262,144，输出 32,000，目标压缩阈值 230,144。`--context` 沿用 v8d 的上下文规则，仅用于与实际服务窗口匹配。原生压缩触发依赖各客户端的计数与检查时机。

- Codex 用 [model_context_window 和 model_auto_compact_token_limit](https://developers.openai.com/codex/config-reference)。CLI 没有最大输出配置项，转发时补入 `max_output_tokens`。`trace/<id>/native` 保存原始头字段、请求体和分块传输体，用转发头 `X-CodeMotion-Request` 关联。
- OpenCode 设置 `limit.context`、`limit.input` 和 `limit.output`。按 [1.19.6 源码](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/session/overflow.ts)，可用空间为输入上限减去 `compaction.reserved`。
- dsh 设置模型和 [compaction-basic](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/compaction/compaction-basic/README.md) 的 `thresholdRatio`、`headroomTokens` 和摘要生成上限。使用镜像内 Node 24.22.3，关闭远端会话日志上传。H4 没有 Files 服务，专用套接字在本机返回 404，触发 [dsh 原生内嵌图片回退](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/llm/llm-deepseek/README.md)。按默认 Files 的 128 MiB 原始容量预留 base64 空间。上传尝试的请求体和本地响应在 `trace/<id>/native/`，计数独立于模型请求。

## 保存与检查

任务容器使用非 root 身份、`--network none`、6 CPU 和 2 GiB 共享内存。容器没有 Docker 端口或套接字，只挂载本条任务的专用模型套接字，代理只允许对应的模型路径。CLI 用 `EMPTY` 作占位。容器内输入、技能、任务正文只读，输出写在 `/home/node/project/results`。原片及工作区均留在 H4。

产物根目录为 `../../data/deepseek-v41-flash-1214/harnesses/<批次名>/<客户端>/deepseek-v4.1-flash/`。

- `goal/<id>.txt` 为实际目标，`workspace/<id>` 包含场景、原生会话、输入配置和渲染日志。通过 v8c 时长、解码及空画面检查后，交付视频硬链接到 `whitebox/<id>.mp4`。通过交付检查不代表视觉质量已经达标。
- `trace/<id>/log` 记录运行配置、镜像 ID、绑定会话 ID、CLI 标准输出、标准错误、控制输入与失败栈。OpenCode 目标作为命令行参数传入，原文见任务文件。
- `trace/<id>/<id>.jsonl`、同名 `.journal.jsonl` 和 `.wire/` 由 v8c 抓包器写入，保留所有应用层报文和未正常结束的部分。未启用滚动删除或外部压缩。保留完整 `trace` 和 `workspace`，不可只复制 CLI 输出。
- `verify.py <批次名>` 在任务停下后读取会话 ID、原生记录、抓包日志和正文，检查会话对应、请求是否有结束记录、正文长度、技能发现和首批请求输出上限。`result` 单独记录成功或失败，`incomplete_responses` 统计未正常结束的响应。
- 加 `--video` 用原任务的镜像断网运行 ffprobe，仅挂载已发布的 MP4，核对帧数和有理数帧率，另报分辨率和时长。
- `python3 -B transcript.py probe01 opencode v8d_9b18ac5c02991f5575fd | wc -l` 可在 H4 直接读取指定会话。Codex 原样输出 JSONL，dsh 解压全部事件，OpenCode 以会话行开头，逐条输出原消息和所属的全部 part。原始数据库或回放文件保留不变。

## 已验证的故障与差异

2026-12-17 在 H4 以源码 `6411fdd`、`9438791` 及本目录后续修复执行。镜像与日志见 `harnesses/build/`，每条运行实际镜像 ID 见 `trace/<id>/log/run.json`。

- `env01` 三种镜像均用 UID 1001 断网启动，读到同一 1280×720、30000/1001 fps、239 帧的只读原片，WebGL2 的 SwiftShader 可用。非模型请求收到 403。
- `offline02` 对三种客户端分别注入终止型 HTTP 400，再按原会话 ID 续跑。错误和续跑前后的报文均可读。
- `probe01` 三种客户端各完成 8 次真实模型调用，均识别紫色手套和装有黄色液体的试管。Codex 和 dsh 各有 6 次在 SSE 终止事件之后关闭连接，原始记录保留为传输未完成。首轮 dsh 的 Files 尝试被拒，未单独记录 multipart 文件。后续在中继读取最后的 HTTP 分块，并单独存储 Files 回退报文。
- Codex 配置和服务端为 262,144，客户端事件中的有效窗口为 249,036，即原生预留 5% 后的值。设置的自动压缩阈值 230,144 低于该值。探测没有触发长上下文压缩。
- OpenCode 原镜像 `08b8dc77` 缺少 ripgrep，原生 skill 工具报错后用 read 加载了正文。更新镜像 `5f8f00a3` 加入 ripgrep 15.0.0。`skill01` 使用本地 SSE 测试服务驱动实际 skill 调用和同会话恢复，原生工具已通过。
- `pressure03` 在三种原生 CLI 中用离线 SSE 模拟用量和摘要。Codex、OpenCode 在报告输入 226,048 token 后继续调用工具，报告 231,168 后发起摘要。dsh 的本地估算还需要真实内容，模拟服务逐次发送 80,000 个字符，第 12 个请求为摘要。三者的下次请求均包含唯一的测试摘要标记，测试端随后故意返回 400 结束。该实验只验证原生压缩和接入逻辑，不计入模型实测。

## 同一原片的完整白模

`scene01` 选 `v8d_9b18ac5c02991f5575fd`。三条任务同用源片和 v8c 工具。模型窗口、输出和压缩阈值分别为 262,144、32,000、230,144。原片完整时长 7.974633 秒，1280×720，共 239 帧，帧率 30000/1001。使用 `python3 -B verify.py scene01 --video` 核对。

- OpenCode 于北京时间 2026-12-17 01:18:21 交付，原镜像 `08b8dc77` 用 read 读取技能。两次预检通过，最终报告 7 个可见实体。帧数、帧率、分辨率和时长都与原片一致。74 次调用全部 HTTP 200，传输均正常结束。SQLite 保留 74 条消息、308 个 part，另有 307 条 CLI 事件。
