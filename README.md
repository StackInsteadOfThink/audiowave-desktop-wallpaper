# 桌面音频波形壁纸 · Audiowave Wallpaper

把 Windows 桌面壁纸变成一块会随声音跳动的黑色画布：电脑里放什么声音（音乐、视频、游戏、网页、直播），它就把系统混音抓过来，在纯黑背景上实时画出波形 / 频谱 / 粒子。不碰麦克风、不联网、不上传任何数据。

- **真壁纸**：挂在桌面最底层，桌面图标在上、鼠标点击穿透、不抢焦点
- **60 种样式** = 15 种形态 × 4 种配色（青蓝 / 熔金 / 翠绿 / 绯红）
- **长度不封顶**：波形和柱子按实际电平铺满整个屏幕，不做高度截断
- **顶部选择条**：鼠标移到屏幕顶端自动弹出，4 个配色页签，点一下即换
- **待机呼吸可开关**：关掉后静音就是彻底静止
- **系统热键**：壁纸模式下点不到窗口，用热键照样切样式、切配色、开关呼吸
- **退出干净**：退出时恢复原来的壁纸，并按进程树结束自己拉起的子进程，任务管理器不留残留

## 下载

到 [Releases](https://github.com/StackInsteadOfThink/audiowave-desktop-wallpaper/releases) 下载，按系统位数选一个，双击即用，不需要装 Python：

| 文件 | 适用系统 |
| --- | --- |
| `AudiowaveWallpaper-Win7-x64.exe` | 64 位：Windows 7 SP1 / 8 / 10 / 11 |
| `AudiowaveWallpaper-Win32.exe` | 32 位：Windows Vista SP2 及以上（含 Win7 32 位、Win11 32 位） |

## 系统要求

exe 里已经带了 Python 运行时，但依赖系统的 UCRT 运行库：

- Windows 10 / 11：自带，装上就能跑
- **Windows 7 SP1**：需要 `KB2999226`（UCRT）+ `KB2533623`
- **Windows Vista SP2**：同样需要 `KB2999226` + `KB2533623`

缺库的表现是双击没反应或提示缺 `api-ms-win-crt-*.dll`，同目录的 `run.log` 会写原因。

## 用法

双击 exe，桌面变成黑色画布、屏幕顶端出现样式选择条。

- 鼠标移到屏幕最顶端（y 方向前 8 像素），选择条自动滑出，1.3 秒不用自动收起
- 点选样式即时切换；点右上角 × 收起；退出按 `Ctrl+Alt+Q`
- 退出后桌面恢复原壁纸，开机自启按 `config.ini` 的设置执行

### 热键（免费版）

| 热键 | 作用 |
| --- | --- |
| `Ctrl+Alt+Q` | 退出壁纸 |
| `Ctrl+Alt+← / →` | 上一个 / 下一个样式 |
| `Ctrl+Alt+↑ / ↓` | 换配色（形态不变） |
| `Ctrl+Alt+1 ~ 9、0` | 直接选当前配色页的第 1 ~ 10 种形态 |
| `Ctrl+Alt+I` | 待机呼吸 开 / 关 |
| `Ctrl+Alt+空格` | 自动轮播 开 / 关 |
| `Ctrl+Alt+H` | 显示 / 隐藏角标提示 |

如果 `Ctrl+Alt` 这一族热键被别的软件（输入法、远程控制、录屏）全占了，会自动降级到 `Ctrl+Shift`，`run.log` 里会写明实际用的是哪个组合。

### 配置文件

第一次运行会在 exe 同目录生成 `config.ini`：

```ini
autostart=1   ; 开机自启（默认）
autostart=0   ; 不自启
```

也可以在选择条里点「开机自启」实时开关。写注册表的位置：

```
HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run
值名：AudiowaveWallpaper
```

### 命令行参数

```
桌面音频波形壁纸.exe --style 24         指定启动样式（1~60）
--window                                普通窗口模式（调试用，ESC 退出）
--demo                                  合成测试信号，不抓系统音频
--autoplay                              启动即自动轮播
--autoplay-sec N                        轮播间隔秒
--no-idle                               静音即静止（关掉待机呼吸）
--no-panel                              不启动顶部选择条
--fps N                                 限帧，默认 50
--list                                  打印 60 个样式名后退出
--shots 目录 --shot-style N             离屏渲染预览图
```

## 60 种样式

15 种形态：

```
01 曲线示意   02 镜像对称   03 频谱柱     04 峰值柱     05 环形光谱
06 圆形频谱   07 双轨示意   08 利萨如XY    09 瀑布彩图   10 扩散粒子
11 涡旋纹     12 中心对称    13 螺旋环     14 呼吸脉冲   15 极坐标双环
```

4 种配色：`01-15` 青蓝 / `16-30` 熔金 / `31-45` 翠绿 / `46-60` 绯红。例如样式 24 = 熔金页 09 号瀑布彩图。

## 预览

![青蓝](preview/palette-01-15-cyan.png)

更多预览图见 [preview](preview)。

## 从源码运行

```bash
pip install numpy pygame soundcard cffi -i https://pypi.tuna.tsinghua.edu.cn/simple

python audiowave_wallpaper.py            # 挂成壁纸
python audiowave_wallpaper.py --window   # 普通窗口调试
python audiowave_wallpaper.py --list     # 看 60 个样式名
```

`style_panel.py` 是屏幕顶端的选择条，主程序会自己拉起它（同一目录即可）。源码需要 Python 3.8+。

## 技术栈

Python + numpy（FFT / 电平）+ pygame（绘制）+ soundcard（WASAPI loopback 抓系统混音）；桌面挂载用 ctypes 调 Win32（`FindWindow` / `SetParent` / `SetWindowLongPtrW`）；热键用 `RegisterHotKey` 线程；选择条是 Tkinter，通过 `127.0.0.1` 的 TCP 命令口和主程序通信。

### Win7 / Vista 兼容层

同一份代码在两个老系统上要改三处，都在源码里，按系统自动判断：

1. **壁纸挂载**：Win7 / Vista 没有 Win8 之后的 `WorkerW` 层，改成挂到 `Progman`（`SHELLDLL_DefView` 之下）。`run.log` 里会打印实际挂载模式；现代系统上可以用环境变量 `AWW_MOUNT_LEGACY=1` 强制走这条老路径做验证。
2. **32 位指针**：32 位 user32 没有 `SetWindowLongPtrW`，自动切到 `SetWindowLongW`；numpy 的 `reduceat` 索引改 `intp`，避免 32 位下 `int64` 报错。
3. **热键**：`MOD_NOREPEAT` 在 Vista 上不支持，会自动去掉；被占用时按 `Ctrl+Alt → Ctrl+Shift → Ctrl+Alt+Shift` 逐级降级。

## 许可证

MIT，见 [LICENSE](LICENSE)。可自由使用、修改、再分发（含商用），保留版权声明即可。

## Pro 版

Pro 版（闭源，只提供 exe）在原有功能之上加了：录制（GIF / MP4）、播放本地音频与视频、导入图片做封面、瀑布图自定旋转角度并导出 PNG。

购买地址：<https://mbd.pub/o/bread/YZaakp9qbA>（面包多，支持微信 / 支付宝）

## 作者

StackInsteadOfThink（堆叠代替思考）· fevergames365@outlook.com
