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

H4 的 `harnesses/comparison-check01/verify.log` 保存路径选择和 4 种版式的合成输入测试。真实成片须等各条任务都交付后再生成。不同客户端和 Claude Code 运行时的网关、引擎和负载有差异，画面对照用于核对动作、外观与接触点，不能直接当作吞吐基准。
