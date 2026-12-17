# 同片对照

`compare.py` 从完整交付的任务中提取原片和视频。输入路径与帧数取自实际运行记录。每个输入必须正常完成，同一原片、同一段时间、同一帧数和同一帧率。脚本仅读源文件，使用断网容器在服务器编码静音对照，并重新解码核对总帧数、时长、频率与画幅。对照文件单独存放在相应批次的 `comparison/` 目录。

## 拍摄试管的 239 帧原片

`scene01` 采用 v8d 的第 1 条视频，1280 × 720，帧率 30000/1001，时长 7.974633 秒。首轮 Codex 和 OpenCode 沿用实验开始时的镜像，分别为 `33e4018d` 与 `08b8dc77`。dsh 为 `58430003`。原生会话、HTTP 报文和工作区可以独立查阅。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/harnesses
python3 -B verify.py scene01 --video
python3 -B compare.py scene01 v8d_9b18ac5c02991f5575fd
```

| 左 | 右 |
| --- | --- |
| 原片 | Codex |
| OpenCode | dsh |

## 同时对比 Claude Code

`scene02` 采用 v8d 的第 245 条视频，1006 × 720，25 帧/秒，时长 5.72 秒。原来的 Claude Code 已交付 143 帧成片。其余三路使用[分发版本](IMAGES.md)，各自新建原生会话并开启报文压缩。共用原片，角色之间不共享工作区、生成场景或回复。

```bash
cd /data/data1/lwm_workspace/gsy/codemotion/exp/harnesses
python3 -B verify.py scene02 --video
python3 -B compare.py scene02 v8d_5df07784548d40a638e7 --claude-run v8d --host h4
```

| 左 | 中 | 右 |
| --- | --- | --- |
| Claude Code | 原片 | Codex |
| OpenCode | 原片 | dsh |

加入 OpenCode 2 的原生目标任务时，使用下列命令。上排从左到右为 Claude Code、原片、Codex，下排为 OpenCode 1、OpenCode 2、dsh。

```bash
python3 -B compare.py scene02 v8d_5df07784548d40a638e7 --claude-run v8d --host h4 --v2-run v2scene02
```

Claude Code 的基准成片来自 v8d，其他结果使用更新的引擎和不同原生客户端。该对照用来检查操作、外观和触点复现，客户端性能评测需另外控制在线负载与请求时段。
