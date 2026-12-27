# 更新记录（Changelog）

本项目版本号唯一来源为 `zones/version.py` 的 `APP_VERSION`；`main.py --version` 输出同一版本号。
格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [1.1.10] - 2026-12-27

### 变更
- 「关于」页的运行方式统一显示为「源码运行（python）」，程序位置固定指向 `main.py`。
- 清理源码中残留的 exe 打包相关注释与分支（`zones/about.py`、`zones/autostart.py`、`zones/config.py`、`zones/panel.py`、`zones/search.py`、`zones/win32.py`、`zones/app.py`）。
- `tests_icons.py`、`tests_liquid.py` 的生成图片改写到 `runtime/`，不再写入仓库根目录。
- 新增 `requirements.txt`（PySide6-Essentials 6.12.0 / Pillow 13.0.0 / numpy 2.4.6）、`config.example.json`、`LICENSE`（MIT）、`THIRD_PARTY_NOTICES.md`。
- `setup.bat` 改为从 `requirements.txt` 安装，默认使用 PyPI 官方 HTTPS 源，移除明文 HTTP 镜像与 `--trusted-host`，修复中文回显乱码，并把 Python 版本要求更正为 3.11+。
- `启动分区桌面.bat` 改为 UTF-8，修复中文提示乱码。
- 重写 `README.md` 为面向使用者的说明；补充测试、恢复步骤、安全说明与已知限制。

## [1.1.9]

- 移除 exe 打包流程与全部构建产物（`打包.bat`、`分区桌面.spec`、`make_dist.py` 等），改为源码运行分发。
- 重新生成应用图标 `assets/app_icon.png` 与 `assets/app.ico`。

## [1.1.8]

- 新增闲时回收：连续 5 分钟无人使用后释放各分区图标位图并归还工作集。
- 新增最大化/全屏时自动挂起，停止轮询并释放图像缓存。

更早版本未保留逐版本发布记录。
