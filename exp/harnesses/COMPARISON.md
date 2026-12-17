# 同片对照

`compare.py` 默认从 `opencode-v2/` 读取 OpenCode 2.5.1。若同批次没有这个目录，会查找分开采集的同名 `v2<批次>/opencode-v2/`，例如 `scene02` 对应 `v2scene02`。也可用 `--v2-run` 指定单独批次。缺少 v2 结果时明确报错。只有 `--legacy-view` 会读取历史 OpenCode 1.x 视频。不会启动旧客户端。

输入来自同一条完整原片和对应的已交付任务。编码前核对视频路径、帧数、帧率与时长，编码后重新解码并核对输出画幅和时序。只在服务器的断网容器中生成静音对照。每个单元格以原片画幅等比适配，不覆盖已生成的视频。`--plan` 在任务完成前可查看选中的路径、标签和仍缺少的成片，不会编码。

## 第 245 行的当前对照

在 H4 的 `/data/data1/lwm_workspace/gsy/codemotion/exp/harnesses` 运行。`scene02` 使用 v8d 第 245 条原片，1006×720，25 fps，143 帧，5.72 秒。Codex 与 dsh 在 `scene02`，OpenCode 2.5.1 独立保存在 `v2scene02`。Claude Code 则来自已完成的 v8d 任务。

```bash
item=v8d_5df07784548d40a638e7
python3 -B compare.py scene02 "$item" --plan
python3 -B compare.py scene02 "$item"
python3 -B compare.py scene02 "$item" --claude-run v8d --host h4
```

默认四屏文件名为 `comparison/<id>-v2.mp4`。

| 左 | 右 |
|---|---|
| 原片 | Codex |
| OpenCode 2 | dsh |

加 `--claude-run v8d` 时文件名为 `comparison/<id>-v2-with-claude.mp4`，中间两格显示同一参考帧。

| 左 | 中 | 右 |
|---|---|---|
| Claude Code | 原片 | Codex |
| OpenCode 2 | 原片 | dsh |

## 读取早期结果

`scene01` 使用 v8d 第 1 条试管原片，1280×720，帧率 30000/1001，239 帧，7.974633 秒。该批只有历史 OpenCode 1.x 结果。使用下列命令查看，文件以 `-legacy.mp4` 或 `-legacy-with-claude.mp4` 结尾。

```bash
python3 -B compare.py scene01 v8d_9b18ac5c02991f5575fd --legacy-view
```

若需要同时查看第 245 行两种 OpenCode 的历史对照，显式组合 `--legacy-view`、`--v2-run`、`--claude-run`。输出 `comparison/<id>-all.mp4`，上排为 Claude Code、原片、Codex，下排为 OpenCode 1、OpenCode 2、dsh。

```bash
python3 -B compare.py scene02 v8d_5df07784548d40a638e7 --legacy-view --v2-run v2scene02 --claude-run v8d --host h4
```

单独比较原片和 Codex 时，加 `--codex-pair` 输出左右双屏，后缀 `-codex.mp4`。这样在没有 OpenCode 2 的批次也能直接复核 Codex 成片。H4 的 `harnesses/comparison-check01/verify.log` 保存路径选择和 4 种网格的合成输入测试。双屏另经 12 帧合成输入验证。不同客户端和 Claude Code 运行时的网关、引擎和负载有差异，画面对照用于核对动作、外观与接触点，不能直接当作吞吐基准。

## H4 上已运行的收尾进程

2026-12-17 北京时间 13:19:21，H4 的两个独立进程已分别用 Linux pidfd 绑定本轮的 Codex 主进程。它们等待对应进程自然退出，不发起模型请求，不干预工具或训练，也不依赖本机 SSH 连接。

| 批次 | 原进程 PID | 收尾 PID | 通过验收后生成 |
|---|---:|---:|---|
| `scene01` | 1119983 | 1798847 | 原片和 Codex 双屏，三套历史记录的独立归档 |
| `scene02` | 2596201 | 1798848 | 双屏、v2 四屏、含 Claude 的六屏，Codex 归档 |

`scene01` 已于北京时间 2026-12-17 15:11:48 完成，`completion/scene01/summary.json` 为 `verified`。双屏文件 `scene01/comparison/v8d_9b18ac5c02991f5575fd-codex.mp4` 为 2560×720、239 帧、30000/1001 fps，左侧原片，右侧 Codex。归档核对了 11,430 个常规文件、12 个符号链接和 3 个额外硬链接，目录和权限一致，报文缺口为零。原始工作区和轨迹未移除。

| `archive-scene01/` 文件 | 原始字节 | 归档字节 | 完整压缩比 | 报文压缩比 |
|---|---:|---:|---:|---:|
| `codex.tar.zst` | 64,210,597,428 | 1,601,731,226 | 40.09 倍 | 68.68 倍 |
| `dsh.tar.zst` | 940,804,914 | 89,752,927 | 10.48 倍 | 25.73 倍 |
| `opencode.tar.zst`（历史） | 1,325,436,182 | 133,649,390 | 9.92 倍 | 28.40 倍 |

运行中请保留原进程。收尾读取已绑定的会话 ID，核验原生目标、交换日志、时长、帧数与画面。归档时保留源目录，只对副本压缩和还原，逐文件校验。已压缩批次另检查 v8c 数据库。若目标失败或成片未通过严格复检，记录失败并保留证据，不生成对应对照。

输出根目录为 `../../data/deepseek-v41-flash-1214/harnesses`。每批的 `completion/<批次>/summary.json` 记录当前阶段、验收结果、视频和归档明细，`events.jsonl` 与 `worker.log` 保存阶段和异常。对照在 `<批次>/comparison/`，完整归档和还原核对报告在 `archive-<批次>/`。状态 `waiting` 表示原任务仍未退出，`verified` 表示收尾检查全部通过，`failed` 需要检查错误。若服务器重启或收尾进程异常退出，可在 H4 本目录执行下面的命令接回。已通过的归档和视频不会重复生成。

```bash
base=../../data/deepseek-v41-flash-1214/harnesses
for run in scene01 scene02; do
    mkdir -p "$base/completion/$run"
    nohup python3 -Bu finish.py "$run" >>"$base/completion/$run/worker.log" 2>&1 </dev/null &
done
```

## 预检后的进展

`python3 -B goal_progress.py scene01` 读取一次原生事件和实际返回给模型的图片载荷。换成 `scene02` 可检查另一条。北京时间 13:17 的结果保存在各自 `completion/<批次>/progress.json`。图像按模型输入内容区分，能识别同一路径上被覆盖的旧版本。

| 首次预检通过后 | shell 命令 / 不同命令 | 看图次数 / 不同载荷 | 成功补丁或文件更改事件 |
|---|---:|---:|---:|
| scene01 | 375 / 375 | 233 / 195 | 22 |
| scene02 | 245 / 239 | 154 / 125 | 19 |

预检验证状态、运动、器材和手部约束，不能代替目标要求的逐帧外观比对。两个会话在预检通过后继续检查手部、灯光和物体轮廓。即使图片内容有变化，也不能据此断定视觉质量持续改善。
