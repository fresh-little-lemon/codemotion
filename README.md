# CodeMotion

面向 Three.js、Blender 等代码生成三维场景、动画和视频任务的模型研发项目。

## 入口

- [多模态轨迹导出](src/codemotion/trajectory/README.md) 从会话和压缩抓包生成 ms-swift 样本，逐行追溯原片、工具调用和图片。
- [Qwen4-35B-A3B 训练](exp/qwen4-sft/README.md) 在 H5 上准备 256K 拼包、启动全参训练并记录私有指标。
- [多客户端白模实验](exp/harnesses/README.md) 在 Codex、OpenCode 和 dsh 中接入白模任务、抓包和交付检查。
- [H4 调优批次](exp/v8f/README.md) 管理 256 并发的 Claude Code 真实任务。
- [Codex 跨会话通信](exp/codex-sessions/README.md) 演示启动、插话、排队和回执。

## 工作区

- 本机只保存源码、轻量配置、脚本和文档，不下载数据、运行产物、模型或镜像包。
- H4/H5 服务器项目目录：`/data/data1/lwm_workspace/gsy/codemotion/`。
- 服务器代码：`exp/<run_id>/`；产物：`data/deepseek-v41-flash-1214/<run_id>/`。
- 服务器环境包：`env/`；有修改的环境放 `env/<run_id>/`。
- 公共管线：`/data/data1/lwm_workspace/public/whitebox-pipeline-v7z-20261211/`。

后续通过 GitHub 同步本机、H4 和 H5 的代码。数据与产物不通过 Git 或本机中转；Git 忽略规则不阻止其他复制工具，传输时也必须只选代码文件。

## 凭据

服务器端 ModelScope 凭据可使用 SDK 的用户级存储或项目下的 `.secrets/modelscope/token`。SwanLab 凭据在 H5 的 `~/.config/codemotion/swanlab.token`。令牌文件权限为 0600，禁止把密钥写入 Git、镜像、命令参数、实验记录或训练数据。
