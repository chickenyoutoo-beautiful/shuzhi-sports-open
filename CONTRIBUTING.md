# 贡献与分支开发指南（Contributing）

欢迎 Fork 本仓库并进行二次开发，尤其是为其他高校的《数智体育》软件补充适配配置或改进自动化稳定性。

## 1. 推荐分支工作流

1. Fork 本仓库，在本地创建功能或高校适配分支：
   ```bash
   git checkout -b adapt/<school-name>
   ```
2. 按 [docs/ADAPTATION_GUIDE.md](docs/ADAPTATION_GUIDE.md) 完成配置探测与实机验证。
3. 新增高校预设请放入 `profiles/<school_slug>.json`，不要修改默认占位文件 `school_profile.example.json` 为特定学校私有信息。

## 2. 提交前必做检查（防敏感信息泄露）

在提交任何代码或配置文件之前，请务必执行：

```bash
python -m unittest discover -s tests -v
python scripts/check_secrets.py
```

**严禁提交以下内容**：
- 个人学号、姓名、密码、`sysToken`、账号档案 `.tar`、`DCStorage`、`rundata.db`
- `school_profile.json`、`shuzhi_state.json`、`shuzhi_runs.json` 等本地运行态文件
- 签名私钥文件（`*.keystore` / `*.jks`）与编译产物（`*.apk`）
- 任何个人域名、私网 IP、商业卡密或支付收款码
