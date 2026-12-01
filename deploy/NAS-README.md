# NAS 部署维护

日常配置只需编辑部署根目录中的两个文件：

| 文件 | 用途 |
| --- | --- |
| `.env` | 管理密码、访问端口、监听地址、运行用户和数据位置 |
| `config.toml` | MonoCloud 凭据和响应密钥、对外订阅地址、Tailscale 等应用设置 |

`.env` 是隐藏文件；使用 `ls -la` 可以看到。两份文件均含私密信息，保持
`600` 权限。不要用示例文件覆盖正在使用的配置。

其他目录无需填写配置：

- `data/`：程序保存的登录状态、订阅凭据和界面选择，勿手动编辑或删除。
- `templates/`：离线官方模板资产；由 `config.toml` 中的 `template_dir` 启用。
- `.deployment/`：部署版本和验证记录。
- `deploy/`：首次安装用的示例文件，修改示例不会改变运行配置。
- `src/`、`tests/`、`docs/` 等：项目源码和文档。

管理账号为 `admin`，密码是 `.env` 中的 `MONOCLOUD_WEB_PASSWORD`。管理页面
地址见 `config.toml` 的 `server.public_url`。管理账号与 MonoCloud 账号独立。

## 应用配置变更

```sh
cd ~/docker/monocloud-to-subscription-link
export PATH=/usr/local/bin:$PATH
docker compose config --quiet
docker compose up -d --no-build --force-recreate
docker compose ps
```

上面命令适用于修改 `.env`、`config.toml` 或安装已导入的新镜像。应用使用的
是 `monocloud-subscription:local` 镜像；更新时先构建或导入对应 NAS 架构的
镜像。修改模板资产后也需检查应用生成结果。

## 查看运行状态

```sh
docker compose ps
docker compose logs --tail=50 subscription
```

不要运行 `docker compose down -v`。备份应放在部署目录外。备份包含凭据，
保持备份目录私有，并在验证升级成功后按需清理。
手动备份 `data/` 前先停止此服务，完成后再启动。详细说明见
`docs/deployment.md`。
