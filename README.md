# SmartKeeper

[中文](#安装) | [English](#install)

AI 当主持人的文字跑团。/ A text tabletop RPG run by an AI game master.

---

## 安装

只支持 Windows 10 / 11。

1. 点本页上方绿色的 **Code** 按钮 → **Download ZIP**，下载后解压。
2. 打开解压出来的文件夹，双击 **setup.bat**。
   - 如果出现“Windows 已保护你的电脑”：点 **更多信息** → **仍要运行**。
3. 按提示回答：
   - 用哪家 AI：输入 `1`、`2` 或 `3`
   - 粘贴那家 AI 的 API key（获取地址见下面）
   - 设一个管理员密码（输两遍）
4. 等它装完，第一次大约 10 分钟。中途弹出窗口问要不要允许，点 **是**。
5. 装完浏览器会自动打开管理后台，用刚才的密码登录。

API key 从这里获取（按用量收费）：
- Claude：https://console.anthropic.com/settings/keys
- ChatGPT：https://platform.openai.com/api-keys
- DeepSeek：https://platform.deepseek.com/api_keys

### 装好以后

- 桌面上的 **SmartKeeper**：打开管理后台。
- 桌面上的 **SmartKeeper Update**：更新到最新版。更新前会自动备份数据。
- 开机后它会自己启动，不用管。
- 刚才下载解压的文件夹可以删掉。
- 自带一套示例规则书，可以直接开局，也可以照着改。更新时它会跟着更新（已经开始的局不受影响）。

### 叫朋友来玩

朋友要和你连在同一个网络（比如同一个 Wi-Fi）。从桌面的 **SmartKeeper** 进管理后台，建好一局后，把里面的玩家链接发给他们。

### 出问题了

先双击桌面的 **SmartKeeper Update** 再试一次。还不行的话，把 `SmartKeeper\data\server.log` 这个文件发给懂行的人看。

---

## Install

Windows 10 / 11 only.

1. Click the green **Code** button at the top of this page → **Download ZIP**, then unzip it.
2. Open the unzipped folder and double-click **setup.bat**.
   - If you see "Windows protected your PC": click **More info** → **Run anyway**.
3. Answer the questions:
   - Which AI: type `1`, `2` or `3`
   - Paste that AI's API key (where to get one: see below)
   - Choose an admin password (type it twice)
4. Wait until it finishes (about 10 minutes the first time). If a window asks for permission, click **Yes**.
5. Your browser opens the admin page. Log in with your password.

Get an API key here (you pay for what you use):
- Claude: https://console.anthropic.com/settings/keys
- ChatGPT: https://platform.openai.com/api-keys
- DeepSeek: https://platform.deepseek.com/api_keys

### After installing

- **SmartKeeper** on your desktop: opens the admin page.
- **SmartKeeper Update** on your desktop: updates to the latest version. Your data is backed up first.
- It starts by itself when you turn on the computer.
- You can delete the folder you downloaded and unzipped.
- An example rulebook comes with it. You can start a game with it right away or use it as a starting point. It is updated along with SmartKeeper (games already running are not affected).

### Inviting friends

Your friends need to be on the same network as you (for example the same Wi-Fi). Open the admin page from **SmartKeeper** on your desktop, create a game, and send them the player links from there.

### Something went wrong

Double-click **SmartKeeper Update** on your desktop and try again. If that doesn't help, send the file `SmartKeeper\data\server.log` to someone technical.

---

技术细节 / Technical details: [deploy/README.md](deploy/README.md)
