# CodeMotion

面向 Three.js、Blender 等代码生成三维场景、动画和视频任务的模型研发项目。

## 工作区

- 本机只保存源码、轻量配置、脚本和文档，不下载数据、运行产物、模型或镜像包。
- H4/H5 服务器项目目录：`/data/data1/lwm_workspace/gsy/codemotion/`。
- 服务器代码：`exp/<run_id>/`；产物：`data/deepseek-v41-flash-1214/<run_id>/`。
- 服务器环境包：`env/`；有修改的环境放 `env/<run_id>/`。
- 公共管线：`/data/data1/lwm_workspace/public/whitebox-pipeline-v7z-20261211/`。

后续通过 GitHub 同步本机、H4 和 H5 的代码。数据与产物不通过 Git 或本机中转；Git 忽略规则不阻止其他复制工具，传输时也必须只选代码文件。

## 凭据

服务器项目私有密钥位置：`.secrets/modelscope/token`（权限 0600，不提交 Git）。后续会话在服务器程序内部读取，不打印、不复制到产物或镜像。

ModelScope token 使用服务器用户级凭据存储，不放在项目、配置示例、日志或 Git 中。脚本从 SDK 凭据或受控环境变量读取，不硬编码。
