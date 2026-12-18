# 部署到 Hugging Face Spaces

1. 在 Hugging Face 新建 Space，SDK 选 Docker，模板选 Blank，可见性选 Public。
2. 把本目录的 `Dockerfile` 和 `README.md` 上传到 Space 仓库根目录（`README.md` 开头的元数据指定了 `sdk: docker` 与 `app_port: 8092`）。本文件不用上传。
3. Space 构建完成后，应用地址为 `https://<用户名>-<Space 名>.hf.space`，Space 页面内嵌同一地址。

说明：

- 基础镜像标签 `1.1` 随每次 1.1.x 发布更新；在 Space 设置里点 Factory reboot 即可拉取新镜像。
- 演示没有身份认证，任何访客都能上传文件、发起构建，重启后复原。不要在公开 Space 上配置模型密钥或连接真实数据库。
- 需要模型能力时，在 Space 设置的 Secrets 里填 `.env.example` 中的同名变量，并把 Space 改为 Private。
