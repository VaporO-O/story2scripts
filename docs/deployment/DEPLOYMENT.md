# Docker 部署与访问控制

[项目首页](../../README.md) · [后台任务](TASK_LAYER_GUIDE.md) · [运行指标](OBSERVABILITY.md)

## 单实例启动

在项目根目录执行，无需在宿主机安装 Python。

```bash
docker compose up -d --build
docker compose ps
```

容器健康后访问[工作台](http://127.0.0.1:8000)和[健康检查](http://127.0.0.1:8000/api/health)。[Compose 配置](../../compose.yaml)默认绑定宿主机 `127.0.0.1:8000`。端口冲突时在根目录 `.env` 中设置 `STORY2SCRIPT_PORT=8001`。使用 Python 直接运行时可在启动命令末尾加 `--port 8001`。

容器使用单个 Uvicorn Worker。工作台供应商配置写入容器的 `/data/config`，AI 配置文件为 `/data/config/.env`。宿主机的 Compose 变量与容器内模型配置分开管理。

## 日志、更新和存储

```bash
# 查看日志
docker compose logs -f story2script

# 更新代码后重建容器，数据卷会保留
docker compose up -d --build

# 停止并移除容器，数据卷仍会保留
docker compose down
```

命名卷 `story2script-data` 挂载到 `/data`，保存任务数据库、配置与密钥、模型缓存、会话、指标和文件工作区。备份时请保护其中的敏感数据。`docker compose down -v` 会删除数据卷。

默认部署只启动 Web 容器，使用本地 SQLite 与线程池处理任务。镜像包含 Word 导出和持久化向量索引扩展，无需部署 Redis 或 Celery。

## 访问控制与输入边界

- 默认适用于本机访问。对外提供服务前，配置 HTTPS 和访问控制。设置 `STORY2SCRIPT_API_TOKEN` 后，受保护的 API 请求需携带 `Authorization: Bearer <token>`。首页、接口文档和健康检查仍公开。容器部署需要将此变量传入容器运行环境。
- [MCP 文件工具](../guides/MCP.md)对路径解析后检查允许目录。默认使用服务启动目录，`STORY2SCRIPT_FILE_ROOTS` 可以用分号分隔多个根目录。Compose 将目录限定为 `/data/files`。
- [输入检查](../../src/story2script/security.py)会拦截命中特定注入模式的 Agent 目标。小说正文中的可疑内容通过 `security_warnings` 提示。提交到外部模型前要确认可发送的内容范围。
- 模型客户端和任务失败处理会对常见密钥及服务地址脱敏。分享日志前请检查文本、路径和其他敏感信息。
