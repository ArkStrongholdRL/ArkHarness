# 打包与发布

Windows x64 发布包保留项目目录结构。解压到新目录后，按[首次准备](../../README.md#首次准备)同步依赖、配置设备、准备引擎和权重。升级时保留旧目录里的配置与对局记录，按需迁移。

## 本地构建

在有 Git、Python 3.12 和 uv 的仓库根目录运行以下命令。

```powershell
python tools/build_release.py
Get-FileHash dist/*.zip -Algorithm SHA256
```

构建脚本读取当前 HEAD。未提交的工作区改动不会进入 ZIP。依赖声明与锁文件有改动时，需先执行 `uv lock` 并一起提交。脚本检查锁文件、必要入口和 ZIP 完整性，在 `dist/` 输出 ZIP 及对应的 `.zip.sha256`。

包内的 `config.yaml` 来自 [发布模板](../../packaging/config.yaml)，默认单局、关闭直播和部署截图。打包范围见 [build_release.py](../../tools/build_release.py)。虚拟环境、用户配置、模型权重、引擎、OCR 模型、生成的游戏目录、日志及调试样本均不随包分发。

## GitHub Releases

1. 更新 [pyproject.toml](../../pyproject.toml) 的项目版本，运行 `uv lock`，提交并合并待发布改动。版本采用 `X.Y.Z`。
2. 从 Actions 手动运行 **Windows release** 可以预览构建产物。手动运行只上传工作流附件。
3. 在待发布提交上创建并推送与版本一致的标签，例如 `git tag v0.1.0` 和 `git push origin v0.1.0`。标签与项目版本不一致时构建会中止。
4. 工作流在 Windows 构建，在独立任务中核对 SHA256 并创建 GitHub Release 草稿。检查附件、外部依赖说明和更新记录后人工发布。请下载带 `windows-x64` 的 ZIP，GitHub 自动生成的源码包使用仓库原始配置。
