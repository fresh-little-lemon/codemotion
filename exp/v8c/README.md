# CodeMotion v8c · 真实视频转 Three.js 白模

本轮使用 DeepSeek-V4.1-Flash-1214 的 Messages 服务和 Claude Code 2.1.310。每台机器维持 256 个任务，H4、H5 各自调度 1,500 条。为接管在途容器，沿用 v8b 的批次目录和样本 ID。不要根据 ID 判断实际镜像版本。

## 新建独立批次

在本目录准备好下面的镜像与 Python 依赖。输入 JSONL 每行提供 id、video（绝对路径）、duration_s、clip_start、clip_seconds、body_instruction，可另附 frames 和 fps。运行前可加 --plan 检查路径。每台使用不同输出目录。命令默认 256 并发，可通过 --concurrency 修改。

```bash
python3 run_batch.py --items /path/items.jsonl --output /path/new-run --endpoint http://127.0.0.1:18105 --image codemotion:v8c-fps
```

本地磁盘默认自动压缩，--storage raw 保持完整原样。H5 共享盘请选择 --storage external --state-dir ~/.local/state/codemotion，配合 H4 的 wire.py watch 监听实际输出根目录。原批次接管使用下文的 launch.py。

## 从仓库运行

在 Linux 主机进入本目录。代码、场景工具、模板与渲染器随仓库提供。需要 Docker、Python 3.10+、模型服务和输入视频。H4/H5 已有基础镜像。离线重建时从 CodeMotion 自己的 env/v8b/kit.tar 加载，镜像包含 Claude CLI、Node、Vite 依赖、FFmpeg、Chromium 和 Playwright。

```bash
docker load -i ../../env/v8b/kit.tar
docker tag 4980b80908d8 codemotion-base:4980b80908d8
docker build --pull=false --network none -t codemotion:v8c-fps .
python3 -m pip install --target ../../env/v8c/libs -r requirements.txt
export PYTHONPATH="$(realpath ../../env/v8c/libs)"
python3 -B test_wire.py
```

确认 model.json 的本机网关可达。服务接受 262144 token，自动压缩窗口 245760，effort 取 ultracode。后两项沿用共享盘 v7prod、v7f 配置，交接包未提供 H3 生产配置。测试样例无需凭据，使用私有服务时改用未提交的 model.private.json 并在各机配置中引用。

首次准备数据时在 H4 执行一次 `python3 prepare.py`。从 selected 中按分片固定种子抽取 3000 个不同片段，ffprobe 读取视频流，奇偶分配。已有批次直接复用 items.jsonl。新批次修改 prepare.py、两份配置路径及 H5 状态库路径，使用独立的空目录。禁止两个调度器操作同一批次。

在 H4 的本地文件系统运行压缩服务，H5 的数据通过共享挂载可见。先启动两台的压缩监听，再分别启动各机调度器。运行中的批次可直接查看日志，不要重复启动。

```bash
base=/data/data1/lwm_workspace/gsy/codemotion/data/deepseek-v41-flash-1214/v8b
suffix=claude_code/deepseek-v4.1-flash
mkdir -p "$base/h4/$suffix" "$base/h5/$suffix"
nohup python3 -Bu wire.py watch "$base/h4/$suffix" "$base/h5/$suffix" > ../../env/v8c/compact.log 2>&1 </dev/null &
# 以下在 H4、H5 各执行一次
python3 -Bu launch.py
```

H5 的 SQLite/WAL 在 ~/.local/state/codemotion/v8b/h5/batch_state.sqlite3。H4 位于批次根目录。SIGTERM 仅解除调度，重启同一配置接管在途容器。SIGINT 终止本批在途容器。监控 batch_log.jsonl、meta/manifest.jsonl 和调度输出。

## 数据与恢复

每条记录的 whitebox/<id>.mp4、workspace/<id>/project/scene、原生会话、goal 和 trace/log 继续按原路径可读。成功后清理可重建的 node_modules 目录。主仓回收逻辑取自 fbb1cfd1，周期检查已终结的代理，按 batch、item、attempt 及 Docker 身份核实归属。

原始模式关闭 wire.py 即可。新代理保持 CAPTURE_RETAIN_EXCHANGES=0。开启压缩后，独立进程按 JSONL 提交顺序读取已关闭的请求、传输体和响应。FastCDC 划分 4–64 KiB 的块，会话内用 BLAKE2b 去重，zstd 3 压缩；SQLite 存储路径、偏移和请求 ID。逐文件回读匹配后，在事务提交后释放已归档的 bin。中断期间原始文件继续积累，重启读取已提交位置。无结束记录的原始文件保留。JSONL、journal、工具日志和应用层报文均可恢复，未记录 TCP 层网络包。保存或迁移时将 trace/<id> 和 wire-store/<id>.sqlite 一同保留，另保留 workspace 和批次状态。

```bash
db="$base/h4/$suffix/wire-store/$item.sqlite"
python3 wire.py lookup "$db" "$exchange_id"
python3 wire.py read "$db" "$relative_path" 0 4096 > /tmp/cm-sample.bin
python3 wire.py check "$db"
python3 wire.py restore "$db" "/tmp/restore-$item"
```

完整恢复在任务结束和入库追平后执行，目标必须是新目录。旧滚动策略缺失的交换登记在 gaps 表，restore 退出码 2 表示有缺口。v8b 首批 513 个会话受影响。旧批次过渡期的 pin.py 仅为仍在滚动清理的会话暂存硬链接，新任务不需要。训练筛选应同时确认任务成功、入库偏移与 JSONL 大小相同、gaps 为空、journal 没有未结束调用，并按需检查原片和输出的帧数。

## 版本来源及已验证范围

v7z 交接的 goal、技能、手部与器材、持物接口、状态检查、预检、渲染器均保留。H4 实际镜像中的 kit-v6e 与交接的 kit-v6d 源码核对一致。去掉依赖历史机器和同事目录的批量脚本，保留 gate0、gate2 和单条检查工具。原始 v7z 默认渲染 15 fps。v8c-fps 默认按视频流平均帧率及帧数渲染，显式 --fps 仍然有效。变帧率片段按平均帧率输出，不逐帧复现原始 PTS。任务完成只代表交付检查通过，视觉质量需另评。

2026-12-15 在 H4/H5 以 057ee03 的 Git 导出目录断网构建，并验证 CLI、渲染器、预检入口。两条重渲分别得到 25 fps、144 帧和 25000/833 fps、50 帧。压缩回归覆盖重复正文、分段读取、空响应、传输体、失败回退和重启。新策略早期 104 个会话的 3447 次已入库交换，正文 19.30 GB，存储约 0.91 GB，不含工作区、日志及视频。
