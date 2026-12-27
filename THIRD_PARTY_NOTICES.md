# 第三方声明（Third-Party Notices）

分区桌面（Desktop Zones）以 MIT License 发布（见 `LICENSE`）。本项目在运行或分发时使用/参考了下列第三方组件与素材。

## 运行时依赖（由 `requirements.txt` 安装）

| 组件 | 版本 | 许可证 | 说明 |
|---|---|---|---|
| PySide6-Essentials（Qt for Python / Qt 6） | 6.12.0 | LGPL-3.0（Qt 双重授权，本项目按 LGPL 使用） | 提供 QtCore / QtGui / QtWidgets。以 wheel 形式动态链接，未修改 Qt 源码。LGPL 全文：https://www.gnu.org/licenses/lgpl-3.0.html ；Qt 许可证说明：https://www.qt.io/licensing/ |
| shiboken6 | 6.12.0 | LGPL-3.0 | PySide6 绑定层，随 PySide6-Essentials 自动安装 |
| Pillow | 13.0.0 | MIT-CMU（HPND） | 仅 `zones/glass.py` 用于图像模糊 |
| numpy | 2.4.6 | BSD-3-Clause | 仅 `zones/liquid.py` 用于液态玻璃折射计算 |

上述依赖通过 PyPI 官方源安装，不随本仓库再分发源码或二进制。用户运行 `setup.bat` 即从其官方发行渠道获取。

## 参考的算法与数据

| 项目 | 许可证 | 使用方式 |
|---|---|---|
| ImGenie（https://github.com/aiekick/ImGenie） | MIT，Copyright (c) 2025-2026 Stephane Cuillerdier (aka Aiekick) | `zones/genie.py` 的"神灯"收放动画参考其算法思路（逐条压缩纹理、`cellsV=20`、Compress 模式），为独立实现，未复制其源代码 |
| pypinyin（https://github.com/mozillazg/python-pinyin） | MIT | `zones/pinyin.py` 内嵌的汉字读音表由 pypinyin 的数据离线生成，仅保留搜索所需的无声调读音 |

## 图标与素材

- `assets/app_icon.png`、`assets/app.ico`：项目作者提供并确认可随本项目以 MIT 许可证发布。
- 界面字体：使用 Windows 系统自带的「Microsoft YaHei UI」，未随仓库分发任何字体文件。
- 截图：当前仓库不含截图。后续补充的截图仅使用演示环境。

## 商标声明

Windows 是 Microsoft Corporation 的商标。Qt 与 PySide 是 The Qt Company Ltd. 的商标。本项目与上述公司无关联，也未获其背书。
