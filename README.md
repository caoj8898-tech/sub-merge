# sub-merge v1.0 — 三台服务器的订阅合成一个总链接

把 CC、DD、Oracle 三台上 40 版生成的管理员订阅，合成一个总订阅链接，
客户端只加这一个链接，就能看到三台的所有节点，都在一个组里。

## 单机版还是 VPS 版？结论：VPS 版

| 方案 | 行不行 | 问题 |
|---|---|---|
| 单机版（手机/电脑上合一次，生成一个静态文件） | 能合，但不好用 | 合出来的文件还得有个地方 24 小时挂着给手机同步；手机一关、电脑一睡链接就死；CC 是临时隧道，域名一换就得手动重新合一次、客户端重新同步一次 |
| **VPS 版（推荐，本软件）** | **行** | 装在 DD 上常驻，每次客户端同步时实时去拉三条源订阅、现场合并（60 秒缓存）；CC 域名换了只改合并服务里的一行配置，客户端的总链接永远不变；某台源挂了也不影响另外两台的节点 |

客户端本身也能加 3 条订阅，但那是 3 个分组，不是 1 个组，所以要服务端合并。

## 它怎么合

- 每台 40 版的订阅都是 base64 编码的节点列表（一行一个链接），地址形如 `https://<隧道域名>/<UUID>/sub` 或 `http://<IP>:8080/<UUID>/sub`。
- 服务每次收到请求就去拉这 3 条源订阅，解开 base64，逐行合并，再重新 base64 编码后返回。
- **改名**：三台的节点名都叫 `<J> ...`，直接合会重名、客户端分不清。所以每个节点前面加服务器前缀：`[CC] <J> VLESS-WS-TLS`、`[DD] <J> ...`、`[Oracle] <J> ...`。VMess 节点的名字在 base64 JSON 的 `ps` 字段里，也一起改。
- **去重**：同一个节点（服务器/端口/凭证完全相同）在两份源里出现只保留一份。
- **容错**：一台源拉不到（比如 CC 临时隧道死了），另外两台照常合并返回，不会整个订阅 404，状态页会标出哪台失败了。
- 只支持默认的 v2rayn 格式订阅（`/<UUID>/sub`），不要填 `/clash` 那种。

## 总链接长什么样

装在 DD 上、走 DD 的固定隧道后，客户端只加这一条：

```
https://dd.corg.cc.cd/<TOKEN>/sub
```

- `/<TOKEN>/sub`：合并后的 base64 订阅（客户端用的就是这个）
- `/<TOKEN>/sub.txt`：明文版，一行一个节点链接（排错用）
- `/<TOKEN>/status`：每台源拉到几个节点、哪台失败了
- `/`：状态页

TOKEN 是你自己设的一串随机字符，相当于总订阅的密码，别公开。

## 安装（在 DD 上跑，107.174.123.59）

```bash
# 1. 把 config.example.json 复制成 config.json，填好 3 条真实订阅链接和 TOKEN
#    订阅链接从每台的 cj 菜单 1（看节点）里复制，就是那条 /<UUID>/sub
#    CC 填它现在的临时隧道域名那条；DD 填 https://dd.corg.cc.cd/<UUID>/sub
# 2. 传到 DD 的 /tmp/sub-merge/，然后：
bash install.sh            # 只装服务，http://DD-IP:25900/<TOKEN>/sub
bash install.sh --nginx    # 再加 nginx 转发，走固定隧道 https://dd.corg.cc.cd/<TOKEN>/sub（推荐）
```

- 服务是 Python 标准库写的，无依赖，不动 sing-box、不动 s-ui、不动 corg-panel。
- 端口 25900，只监听本机（127.0.0.1），对外只通过 nginx/隧道走。
- 已有的 config.json 重装时不会被覆盖。源订阅地址变了（比如 CC 换了临时隧道域名）：
  编辑 `/etc/sub-merge/config.json`，再 `systemctl restart sub-merge`，客户端不用动。

## 文件

- `sub_merge.py` — 服务本身
- `config.example.json` — 配置模板（不要把填了真实 UUID 的 config.json 发给别人）
- `install.sh` — 安装脚本（含可选的 nginx 转发）
- `systemd/sub-merge.service` — systemd 服务
- `tests/test_merge.py` — 本地测试（模拟 CC/DD/Oracle 三份订阅 + 一台挂掉的源）

## 测试结果（本地模拟，2026-12-05）

`python3 tests/test_merge.py`：**11/11 通过**。
模拟了 CC 3 个节点、DD 3 个节点（含 1 个与 CC 完全相同的重复节点）、Oracle 1 个节点、另 1 台源挂掉：
合并后 6 个节点，名字都带了 `[CC]/[DD]/[Oracle]` 前缀，VMess 的 `ps` 也改了，挂掉的源只在状态页报错、不影响合并，错 TOKEN 返回 404。
**还没在真服务器上验证**，装到 DD 后需要实测一次：总链接能拉到 57 个节点（3 台 × 19 个协议，装满的话），每台各挑一个节点测通。

## 备选

- 不想占 DD 也可以装在 Oracle 上，但 DD 最轻、又有固定隧道，是首选。
- 也可以做成 Cloudflare Worker 版（像 yt-jump 那样，不占 VPS），如果以后想换再说，合并逻辑是一样的。
