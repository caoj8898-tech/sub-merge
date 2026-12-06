# sub-merge v3.9 — 三台服务器的订阅合成一个总链接

把 CC、DD、Oracle（以及以后加的任何服务器）上 40 版生成的管理员订阅，
合成一个总订阅链接，客户端只加这一条，就能看到所有服务器的节点，
都在一个组里。

## 一键安装（复制粘贴就能用）

```bash
rm -rf /tmp/sub-merge-release /tmp/sub-merge-release.tar.gz && curl -fsSL https://github.com/caoj8898-tech/sub-merge/archive/81b23d0bb4971a70fe7c116adc2276782e3fb701.tar.gz -o /tmp/sub-merge-release.tar.gz && echo '16ac0ff390e304d02e49557d5d6b7d053b0acf296a5b456835252bb9392632d9  /tmp/sub-merge-release.tar.gz' | sha256sum -c - && mkdir -p /tmp/sub-merge-release && tar xz -C /tmp/sub-merge-release --strip-components=1 -f /tmp/sub-merge-release.tar.gz && cd /tmp/sub-merge-release && SUB_MERGE_RELEASE_COMMIT=81b23d0bb4971a70fe7c116adc2276782e3fb701 SUB_MERGE_RELEASE_SHA256=16ac0ff390e304d02e49557d5d6b7d053b0acf296a5b456835252bb9392632d9 bash install.sh --nginx --register-self --name DD
```

这行装的是一个固定版本（不是活的 main）：先下载、验 SHA-256，
通过了才解压安装。`<COMMIT>` / `<SHA256>` 是发布时填的版本号和
校验和（见下面“发布新版本”）；装完合并服务会把这个 pin 记下来，
之后它打印的 agent 一键命令也装同一个固定版本、同样先验再装。
装在 DD 上（固定隧道，最顺手）。装在别的服务器上，把 `--name DD` 换成
那台的名字；不写 `--name` 就按域名/IP 自动取名。装完按下面“怎么装”
第 2 步给其他服务器装 agent。

## v3.0 自动版：不用再手填订阅链接了

v1/v2 有个毛病：每加一台服务器、每换一次 CC 的临时隧道域名，都得手动
去改合并服务的配置。v3.0 改成**注册制**，一次装好，以后基本不用管：

- 每台 sing-box 服务器上装一个很小的 agent（`agent/register.sh`，
  每 5 分钟跑一次），自己读本机的 `/etc/sing-box/install.env`，
  拼出自己**当前**的订阅链接，自动上报给合并服务。
  隧道域名换了、UUID 换了、服务器重装了，下一次上报就自动更新，
  合并服务那边不用改任何东西，客户端的总链接也永远不变。
- 合并服务收到上报先**校验**：真的去拉一次那个订阅链接，拉到节点
  才收下；写错的链接、空订阅、没开订阅的服务器，一律拒绝，不会
  污染总订阅。
- 服务器 15 分钟没上报就自动从总订阅里掉线（`/status` 里标为 stale，
  能看到它最后一次上报是什么时候），恢复上报就自动回来。
- 同一台服务器（按订阅里的 UUID 认）换了域名只更新同一条记录，
  不会重复出现两次。

**两个密码，分清楚：**
- `TOKEN`：总链接的密码，放在客户端链接里，
  `https://<合并服务域名>/<TOKEN>/sub`。
- `REGISTER_TOKEN`：agent 上报的密码，**只在服务器之间用，绝不能
  放进客户端链接、也不能放进公开仓库**。知道它的人才能把一台
  服务器加进总订阅。两个密码必须不一样，安装时自动生成。

**警告：总链接等同于三台服务器的 root 级代理凭证。**总订阅里是三台
服务器全部节点的管理员 UUID 和 Trojan 密码（明文），谁拿到链接就能
用全部节点。只通过 https 分发，绝不要发到群聊、公开笔记或任何别人
能看到的地方；泄露了就用菜单选项 1（换全部凭证）或选项 3（一键换
全部服务器凭证）轮换，旧链接、旧节点随之全部失效。

## 装在哪台都行

合并服务装在哪台 VPS 上都可以，DD（固定隧道）最
顺手，但不是必须。以后想换一台装，重新跑一遍 `install.sh`，再让
各台 agent 改一下上报地址（`agent/install-agent.sh` 重新跑一次，
传新的合并服务地址和上报密码），就迁过去了，总链接的域名跟着
合并服务走，客户端重新同步一次新链接即可。

## 怎么装

### 1. 装合并服务（任选一台 VPS，建议 DD）

```bash
# 把整个 sub-merge 文件夹传到服务器的 /tmp/sub-merge/，然后：
bash install.sh --nginx --register-self
# --nginx: 加 nginx 转发，走本机的 Argo 隧道
# --register-self: 顺便把本机也注册成一个源（本机也是 sing-box 服务器时）
```

不用先填任何订阅链接。装完它会打印两行，**保存好**：

```
Merged subscription: https://<隧道域名>/<TOKEN>/sub
Register token (agent secret, DO NOT put in a client link): <REGISTER_TOKEN>
```

TOKEN 和 REGISTER_TOKEN 是安装时自动生成的，存在
`/etc/sub-merge/config.json` 里。重装不会覆盖已有的配置文件。

### 2. 在每台 sing-box 服务器上装 agent（包括合并服务那台，如果没用 --register-self）

```bash
# 在 CC / DD / Oracle 每台上分别跑（agent/ 文件夹一起传上去）：
bash agent/install-agent.sh --merger-url https://<你的合并服务域名> \
    --register-token <上面那个 REGISTER_TOKEN> [--name CC]
# --name 可不填，不填就按订阅链接自动推导前缀（见下）
```

agent 会立刻上报一次，之后每 5 分钟自动上报一次
（`sub-merge-agent.timer`）。装完去看
`https://<隧道域名>/<TOKEN>/status`，每台都 OK、节点数对了就行。

**不想用 agent 了就卸载：** 在那台服务器上跑
`bash agent/install-agent.sh --uninstall`，删掉 agent（定时器/服务、
`/opt/sub-merge-agent`、`/etc/sub-merge-agent.conf` + `.include`），
卸载前先尽力从合并服务注销本机（源立即离开总订阅；注销不上也不
报错，源 15 分钟没上报后自动掉线）。合并服务不动——一台机器上同时
装了合并服务和 agent 时，卸载 agent 不影响合并服务。想连合并服务
一起卸，用合并服务那台的菜单选项 5（卸载全部），或
`bash install.sh --uninstall-all`。

不用自己拼上面这条命令：合并器安装输出的最后直接打印了一条完整
的一键命令（下载地址、合并地址、上报密码都已填好），复制粘贴到
CC / Oracle 上就能跑，只改末尾的 `--name`。装的是合并服务记录的
那个固定版本，下载后先验 SHA-256 再解压（没记 pin 时会明确警告、
装未经校验的 main 包）。

**不用先在 `cj` 里开订阅。** 这台服务器的订阅如果是关着的
（`WIZ_SUBSCRIBE=no`，比如 CC），agent 安装时会自动帮你开：
把 `install.env` 里的 `WIZ_SUBSCRIBE` 改成 `yes`，再用本机
sing-box 安装脚本自己的 `export_list` / `write_nginx_conf` /
`start_nginx_safe` 重新生成订阅文件和 nginx 配置、启动 nginx，
然后才上报。订阅已经开着的服务器也一样：每次装 agent 都会先
按当前 `install.env` 重建一遍订阅文件和 nginx 配置再上报——
如果 nginx 配置是旧的（比如按旧 UUID 写的，新的
`/<UUID>/sub/v2rayn` 只返回 "sing-box subscription server"、
合并器校验拉到空订阅），这一步就把它修好。以前那版会直接
报错让你先去 `cj` 菜单 6 里开订阅，现在一条命令就够了；
自动开启失败时才会提示你手动去开。

### 3. 以后加服务器 / 换服务器

- **加一台**：在新服务器上跑一遍第 2 步，就进来了，不用动合并服务。
- **换一台 / 重装一台**：重装后重新跑第 2 步，UUID 没变就自动
  续上，变了就当新服务器注册，旧的 15 分钟后自动掉线、24 小时
  后彻底清理。
- **CC 换临时隧道域名**：什么都不用做，下一次上报（5 分钟内）
  自动更新。
- **合并服务换一台机器**：在新机器上跑第 1 步，各台 agent 重新
  跑第 2 步（新地址 + 新上报密码），客户端换成新总链接。

### 不能装 agent 的服务器怎么办

比如 Oracle 那台 SSH 登不上、没法跑命令，就在合并服务的
`/etc/sub-merge/config.json` 里 `sources` 加一条手动源（v2 的老办法），
手动源永不过期。能装 agent 的服务器不用写在这里。

## 发布新版本（固定 commit + pin）

v3.8 的 pin 是坏的：校验和写在 `install.sh` 里，而 `install.sh`
本身就在被校验的包里——填了 pin 再推一次，包的哈希就变了，pin
永远对不上，新装 agent 直接在校验那步断掉。v3.9 的 pin 放在被
校验的包**外面**，而且只 pin 固定下来的版本：

1. 改好代码，提交、推上去，记下这次提交的 commit（40 位）。
2. 算这个 commit 的包的哈希：
   `curl -fsSL https://github.com/caoj8898-tech/sub-merge/archive/<COMMIT>.tar.gz | sha256sum`
3. 把上面一键安装里的 `<COMMIT>` / `<SHA256>` 换成这次的值，
   再提交、推上去。README 里的 pin 指向的是**上一次**提交的包，
   不是包含 README 自己的那个包，所以不会自指。
4. 发完后按上面一键安装重装合并服务：安装时 pin 被记到合并
   服务的 `/etc/sub-merge/release.json` 里（0600），之后它打印
   的 agent 一键命令就装这个固定版本、同样先验再装。

为什么这样 pin 一定对得上：commit 一旦推上去就永远不变，它的
包内容和哈希也就永远不变；pin 存在 README 和合并服务的配置文件
里，这两个地方都不在被校验的包里面，所以包再怎么推也不会让
pin 失效。旧的一键命令（指着旧 commit）也一直能用，因为旧
commit 的包永远都在。

合并服务如果是手动传文件夹装的（没走上面一键安装），它没有
pin：推完版本、算好哈希后，在合并服务那台上跑
`bash install.sh --set-release <COMMIT> <SHA256>` 记一下就行，
不用重装。

## 管理菜单（v3.9）

在合并服务那台机器上敲 `sub` 就打开菜单（install.sh 装上去的，
`/opt/sub-merge/menu.sh`，快捷命令 `/usr/local/bin/sub`）：

1. 换全部凭证 —— 只换**本机**的 UUID、Trojan 密码、订阅密码；换完自动重写全部节点
   配置、重启 sing-box、重启合并服务、重新刷 nginx、重新上报，打印新总链接和二维码。
   旧链接、旧节点全部失效，手机上删掉旧订阅，用新链接重新添加，刷新一次就行。
   注意：只换本机，CC、Oracle 的旧节点不受影响（它们的凭证在各自服务器上），
   要三台一起换用选项 3。
2. 查看合并状态 —— 每台源拉到几个节点、用的什么前缀，中文显示，
   和网页状态页一样（终端里不再是 JSON）。
3. 一键换全部服务器凭证 —— 先换本机（选项 1 的全部内容），再让 CC、Oracle
   在下次上报（5 分钟内）时自动轮换自己的凭证并重新上报，旧节点随之失效。
   换完之后，所有服务器的旧节点和旧总链接全部失效。
   CC、Oracle 的 agent 必须是 v3.4（重装一次 agent 就行），旧 agent 收不到
   轮换指令，只会记一条警告，标记一直留着，重装后下次上报就轮换。
4. 卸载合并服务 —— 删掉本机的合并服务（服务、`/opt/sub-merge`、
   `/etc/sub-merge`、`sub` 快捷命令、nginx 里的合并转发）。agent 不动，
   这台服务器还会继续向它指向的合并服务上报。
5. 卸载全部（合并器+agent） —— 先卸载 agent（并从合并服务注销本机，
   源立即离开总订阅），再卸载合并服务（选项 4 的全部内容）。之后本机
   不再提供总订阅，也不再上报自己的节点。只装了其中一个的机器只删
   那一个，不报错。`install.sh --uninstall-all` 是一样的两步，不用进菜单。
6. 换注册密钥 —— 只换 `REGISTER_TOKEN` 本身（总链接和节点凭证不动）。
   旧密钥在 24 小时内仍可用，三台 agent 会在下次上报（5 分钟内）时
   自动拿到新密钥并更新自己的配置；24 小时后旧密钥彻底失效。新装
   agent 要用新密钥。
0. 退出

## 没有域名、只有 IP 的合并服务怎么访问

合并服务没有隧道域名时，总链接走 nginx，地址里要带 nginx 的端口
（默认 8080）：`http://<服务器IP>:8080/<TOKEN>/sub`。不带端口的
`http://<IP>/<TOKEN>/sub` 打不开——nginx 不在 80 端口上。
`WIZ_NGINX_PORT` 如果是 80，地址就不带端口（`http://<IP>/<TOKEN>/sub`）；
改成别的端口（比如 8443），地址就跟那个端口走。

如果 nginx 根本用不了（没有 nginx 配置，或者 8080 端口被别的程序占了、
或者压根没在监听），安装时会自动改成**直连 TCP 模式**：合并服务直接
监听一个空闲端口（从 18080 开始找），总链接变成
`http://<服务器IP>:18080/<TOKEN>/sub`，不走 nginx。安装输出里会明确
写一句“已自动改成直连 TCP 模式”。已经是 TCP 模式的机器重装也不会
再切回 nginx；想切回去就改 `/etc/sub-merge/config.json` 里的
`listen` 回 `unix:/run/sub-merge/sub-merge.sock` 再重装。

## 每台服务器可以只并一部分节点（v3.1）

默认每台服务器的全部节点都进总订阅。想只并其中几个（比如 CC 只并
CF 的 3 个，不并直连的），装 agent 的时候选：

- 装 agent 时会先列出本机订阅的节点（带编号），输入编号选，
  比如 `1,3` 或 `1-3,5`，直接回车就是全部节点，输入 `all` 也是全部。
- 选好的名字存在这台服务器自己的 `/etc/sub-merge-agent.include`
  里（一行一个名字，空文件 = 全部节点），每次上报（每 5 分钟）都
  一起带给合并服务，合并时只并入选中的名字；本机自己的订阅链接
  不受影响，照样是全量。
- 想改就再跑一次 agent 安装命令：会显示当前已选的编号，直接回车
  保持不变。不想交互也可以用参数：`--include "1,3"` 或 `--include all`。
- **新节点不自动进**：以后在这台服务器上新装一个协议，多出来的节点
  不在已选名单里，不会进总订阅，直到你再选一次。
- `/status` 里每台会显示“已选 X / 共 Y 个节点”；已选的名字如果在订阅
  里找不到了（比如协议删了），也会标出来。
- 不能装 agent 的手动源也可以在 `/etc/sub-merge/config.json` 的
  `sources` 里加 `"include": ["<J> VLESS-WS-TLS"]`，效果一样。
- 没选过的服务器（DD、CC、Oracle 现在这样）默认还是全部节点，不用动。
  旧 agent 上报时不带选择字段，合并服务也不会动它已存的选择。

## 未知服务器怎么标识？（v2.0 就有了，v3 照用）

源订阅**不需要名字**，只填 URL 就行，前缀按这个顺序定，VPS 版和
Worker 版规则相同：

1. agent 安装时写了 `--prefix` / 配置里写了 `prefix`，就用它
2. 没写，写了 `name`，就用 `name`
3. 两个都没写，从订阅 URL 自动推导：

| 订阅 URL 长什么样 | 推导出的前缀 | 例子 |
|---|---|---|
| 域名 | 域名的第一段 | `https://dd.example.com/<UUID>/sub` → `dd` |
| 临时隧道域名 | 子域名前 12 个字符 | `https://random-words-here.trycloudflare.com/...` → `random-words` |
| IP 直连 | IP 后两段 | `http://203.0.113.59:8080/<UUID>/sub` → `113.59` |
| IPv6 直连 | 最后一组 | `https://[2600:1f18::1]:8080/...` → `1` |
| URL 填错 / 读不出来 | `server-1`、`server-2`……按顺序 | — |

4. **重名自动加序号**：两台服务器推导出同一个前缀，第二台自动
   变成 `dd-2`，第三台 `dd-3`。
5. `/<TOKEN>/status` 会告诉你每台实际用的前缀、是从哪推导出来的、
   是手动源还是注册源、最后一次上报是几秒前。

节点改名还是老样子：`[CC] <J> VLESS-WS-TLS`、`[123.59] <J> ...`，
VMess 节点的名字在 base64 JSON 的 `ps` 字段里，也一起改。
同一个节点在两份源里出现只保留一份，去重是在改名前按原始链接算的。

## 端口会不会和节点冲突？

**默认已经没有端口了，不会冲突。** 服务监听 Unix socket
`/run/sub-merge/sub-merge.sock`，nginx 用
`proxy_pass http://unix:/run/sub-merge/sub-merge.sock;` 转发。
本机文件系统里的一个 socket 文件，没有端口可占，sing-box / s-ui /
nginx 的任何端口都碰不到它，节点不可能因此不通。
非要用 TCP 也能自动避让：启动先试配置的口，被占了就往后找，但
**跳过整个 s-ui 段 20390–29023**（25900 就在这个段里），直接去
动态端口段 49152–49251，并把实际用的端口打印到日志里。

## 它怎么合

- 每台 40 版的订阅都是 base64 编码的节点列表（一行一个链接），地址形如
  `https://<隧道域名>/<UUID>/sub/v2rayn` 或 `http://<IP>:8080/<UUID>/sub/v2rayn`。
  注意是 `/sub/v2rayn` 不是裸 `/sub`：裸 `/sub` 在合并服务那台机器上
  会被合并服务的 nginx location 撞上（见下），所以 agent 一律拼
  `/sub/v2rayn`，合并服务也认这个格式（裸 `/sub` 的手动源照样认）。
- 服务每次收到请求就去拉所有源订阅（手动 + 已注册且 15 分钟内上报过
  的），解开 base64，逐行合并，再重新 base64 编码后返回，60 秒缓存。
- **容错**：一台源拉不到，另外几台照常合并返回，不会整个订阅 404，
  状态页会标出哪台失败了。
- 只支持默认的 v2rayn 格式订阅（`/<UUID>/sub/v2rayn`），不要填 `/clash` 那种。

## nginx 转发：必须是精确路径，不能用通用正则

2026-12-05 在 DD 上实测发现的坑：合并服务的 nginx location 如果写成
通用正则 `^/[A-Za-z0-9_-]{8,}/sub$`，会把 DD 自己的
`/<UUID>/sub` 也劫持到合并服务（404），合并服务校验 DD 的订阅时
拉到的就是自己的 404，于是 DD 永远注册不上，总订阅一直是 0。
所以 `install.sh` 现在只写**精确路径**：`/<TOKEN>/sub`、
`/<TOKEN>/sub.txt`、`/status`、`/qr` 和
`/<REGISTER_TOKEN>/register|unregister`，重装时会先删掉旧的
location 再重插，不会重复。

第二个坑（同日 11:22 实测）：合并服务的 location 是插在
sing-box 的 nginx 配置 `/etc/nginx/conf.d/sing-box-sub.conf` 里的，
而 sing-box 每次改配置都会把这个文件**整个重写**（write_nginx_conf），
把合并服务的 location 悄悄删掉。结果就是 `/<TOKEN>/sub`、`/status`、
`/qr`、`/<REGISTER_TOKEN>/register` 全部落回 sing-box 的
`location /`，浏览器只看到一行 `sing-box subscription server`，
客户端拉不到订阅，agent 上报还会被这行 200 文本骗成“已注册”。
修复：location 的插入抽成共用的 `nginx-apply.sh`（装到
`/opt/sub-merge/`），`install.sh` 和 agent 的订阅同步（每次都会调
write_nginx_conf）都调它——只要本机同时是合并服务，就在重写后
立刻把 location 补回来；`register.sh` 也不再只看 HTTP 200，必须
收到 `{"ok": true}` 才算注册成功，否则直接报错并提示重装合并服务。
`install.sh` 装完还会走一遍公网 `/status` 验证，立刻发现路由丢了。

第三个坑（同日 11:32 实测）：DD 的 agent 上报时 curl 连自己的
隧道域名都连不上（HTTP 000），45 分钟一次都没报上，而同样的
POST 从外面发却一次就成功。修复：`register.sh` 发现合并服务就
在本机（上报地址的域名 = 本机自己的隧道域名，且 Unix socket
在）时，直接走 Unix socket 上报，不再绕一圈出 Cloudflare 再回来；
失败时还会把 curl 的具体报错打出来（DNS / 超时 / SSL），不再只
剩一个 000 让人猜。

## 总链接长什么样

- VPS 版（固定隧道）：`https://<你的合并服务域名>/<TOKEN>/sub`
- Worker 版（自定义域名）：`https://sub.你的域名/<TOKEN>/sub`

- `/<TOKEN>/sub`：合并后的 base64 订阅（客户端用的就是这个）；
  浏览器打开这个地址会显示带 240px 二维码的代码页（二维码是
  状态页 120px 的 2 倍），客户端拉取时仍返回原始 base64，不影响订阅
- `/<TOKEN>/sub.txt`：明文版，一行一个节点链接（排错用）；浏览器
  打开同样显示 240px 二维码的代码页
- `/<TOKEN>/status`：每台源拉到几个节点、用的什么前缀、哪台失败了；
  浏览器打开是中文页面，带一个 120px 的小二维码，扫码就能加订阅
- `/<TOKEN>/qr`：合并订阅链接的二维码（SVG，240px），直接打开就能扫
- `/`：只返回“服务正常”四个字（v3.8 起不再公开列出各服务器的名字和节点数；状态在 `/<TOKEN>/status` 里看）
- `POST /register`：agent 上报，密钥放 `X-Register-Token` 请求头里（带 `{"url":...,"name":...,"prefix":...,"hostname":...}`）；旧版 agent 的 `POST /<REGISTER_TOKEN>/register` 仍可用
- `POST /unregister`：agent 注销（同上，密钥放请求头；带 `{"url":...}`）

### 备注名自动显示“合并订阅”

总订阅加进客户端后，备注名默认就是“合并订阅”，不用手动改名，
靠四层（按客户端优先级，先有的先生效）：

1. 订阅链接本身的 `#` 片段：
   `https://<你的合并服务域名>/<TOKEN>/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85`
   （`%E5%90%88...` 就是“合并订阅”的 URL 编码）。v2rayNG、NekoBox、
   SagerNet 这类**不读响应头**的客户端，认的就是链接 `#` 后面这
   段；`#` 后面的内容发请求时自动去掉，服务器收不到，不影响拉取。
   状态页、二维码页、安装时打印的链接都带这段。
2. 响应头 `Profile-Title: base64:5ZCI5bm26K6i6ZiF`
   （Hiddify / Clash / Marzban 等认这个头；头里只能放 ASCII，
   所以用 base64 形式）；
3. 响应头 `Content-Disposition: attachment; filename*=UTF-8''%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85.txt`
   （认 `filename*` 的客户端用它）；
4. 订阅内容第一行 `#profile-title: 合并订阅`（明文，不是 base64:）
   （解开 base64 后第一行就是它，认内容里这行的客户端用它——
   小火箭、Karing、Surge、Quantumult X、v2rayNG、Clash 等都认
   这一行；v3.7 之前这里是 `base64:` 形式，小火箭不认，前缀
   读不到就显示不出名字，2026-12-05 用户实测发现后改成明文）。

2026-12-05 实测：只做第 2–4 层不够——v2rayNG 这类客户端不读
响应头，备注名出不来；加上第 1 层的 `#` 片段后才真正自动命名。
小火箭则是不认第 4 层的 `base64:` 写法，改成明文后才显示。

注意：已经加进客户端的旧订阅不会自动改名——客户端只在**新添加**
时读这些名字，刷新时保留你已有的名字。想看到“合并订阅”，把旧的
那条删掉，重新扫 `/status` 上的二维码（或重新粘贴总链接）加一次。

## Worker 版（v2.0，没变）

`cloudflare/worker.js` 还是 v2.0 的手动版：变量 `SOURCES` 里手填订阅
链接，`TOKEN` 是总链接密码。Worker 版要做到 v3 这种自动上报，需要
KV 存储 + 上报接口，是另一套东西，v3.0 没做——VPS 版已经是自动的了，
Worker 版留着给不想占 VPS 的人用。

注意：Worker 版停在 v2.0，VPS 版已经是 v3.9——Worker 没有注册制、
没有一键轮换、没有菜单，两个版本的功能已经脱节（v3.8 本轮只把
Worker 的 `TOKEN`/`SOURCES` 从 Variables 改成 Secrets，没同步逻辑）。
`TOKEN`/`SOURCES` 现在放 Secrets 里（加密存储，见
`cloudflare/wrangler.toml`），不要放 Variables。

Worker 版注意：`*.workers.dev` 在大陆打不开，客户端在国内同步不到，
所以一定要绑自己的域名（Settings → Domains → Custom domain，例如
`sub.corg.cc.cd`）。免费版每天 10 万次请求，家里用远远够。

## 文件

- `sub_merge.py` — VPS 版合并服务（v3.0 注册制）
- `config.example.json` — 配置模板（`sources` 平时是空数组，手动源才填）
- `install.sh` — 合并服务安装（自动生成两个密码，可选 nginx + 本机自注册；`--uninstall` 卸载）
- `merger-url.sh` — 总链接地址的统一推导（TCP 模式 / 隧道域名 / IP+nginx 端口），install.sh 和菜单共用
- `uninstall.sh` — 合并服务卸载（菜单选项 4 和 `install.sh --uninstall` 共用；agent 不动）
- `nginx-apply.sh` — 把合并服务的 nginx location 插进 sing-box 配置（`install.sh` 和 agent 同步后都会调它，防止 sing-box 重写配置时删掉）
- `agent/register.sh` — agent 上报脚本（读本机 install.env 自动拼订阅链接）
- `agent/rotate.sh` — agent 本地轮换凭证（合并服务回 `{"rotate": true}` 时由 register.sh 调用）
- `agent/uninstall-agent.sh` — agent 卸载（`install-agent.sh --uninstall`、菜单选项 5、`install.sh --uninstall-all` 共用；合并服务不动）
- `agent/install-agent.sh` — agent 安装（写配置 + 装 systemd timer，每 5 分钟上报；`--uninstall` 卸载）
- `agent/sub-merge-agent.service` / `agent/sub-merge-agent.timer` — agent 的 systemd 文件
- `systemd/sub-merge.service` — 合并服务的 systemd 服务（Unix socket）
- `cloudflare/worker.js` / `cloudflare/wrangler.toml` — Worker 版（v2.0 手动版）
- `cloudflare/test_worker.mjs` — Worker 版本地测试
- `tests/test_merge.py` — 合并测试（模拟 CC/DD/Oracle 三份订阅 + 一台挂掉的源）
- `tests/test_qr.py` — 二维码测试（纯标准库 QR 编码，zbar 真扫解码）
- `tests/test_v2.py` — v2.0 测试（前缀推导、重名、Unix socket、TCP 自动选口）
- `tests/test_v3.py` — v3.0 测试（注册/错密码/坏链接/换域名/过期/注销/agent 拼链接）
- `tests/test_install_agent.py` — agent 安装测试（旧配置里的坏值不能覆盖新命令行参数）
- `tests/test_v38.py` — v3.8 安全修复测试（注册冒充被拒、同一 host 更新放行、stale 后覆盖放行、registry/config 写后 0600、token 不进日志、fetch 超大拒绝、重定向到内网被拒、首页未鉴权不泄露、token 比较走 compare_digest、REGISTER_TOKEN 轮换、限流、源总数上限、并行合并顺序、socket 0660、handler 超时、tarball pin v3.9 接线）
- `tests/test_v39.py` — v3.9 发布 pin 测试（固定 commit + pin 在包外面：真的跑一遍 `install.sh`，印出的一键命令对着本地服务器装上，篡改过的包和错的哈希都验不过、什么都不装，没记 pin 时退回未经校验的 main 包并警告）

## 测试结果（本地模拟，2026-12-05；v3.8 新增 2026-12-06；v3.9 新增 2026-12-06）

- `python3 tests/test_merge.py`：**20/20 通过**（含 Profile-Title 头、
  `#profile-title` 行（v3.7 起是明文 `#profile-title: 合并订阅`，小火箭、
  Karing 等都认）、`/qr`、状态页二维码、URL `#` 备注名）。
- `python3 tests/test_qr.py`：**29/29 通过**（zbar 真扫解码，合并链接
  58 字符、100 字符、临时隧道长域名、带 `#合并订阅` 的 95 字符链接都通过；
  终端二维码 `qr_text` 反向解析回矩阵，和网页 SVG 的矩阵完全一致，
  `--qr-text` 命令行也测过；亮白底、每行复位、留白 2 格也都测过）。
- `python3 tests/test_v2.py`：**22/22 通过**。
- `python3 tests/test_v3.py`：**45/45 通过**。
  注册有效源、错上报密码 403、坏链接 400、空订阅拒绝、同一 UUID
  换域名原地更新不重复、未命名源自动得 `[0.1]` 前缀、注销、15 分钟
  没上报自动掉线但状态页可见、agent 从假 install.env 拼出隧道域名
  链接和 IPv6 直连链接、agent 上报时 sing-box 文本冒充 200 必须失败、
  真合并服务返回 `{"ok": true}` 才算注册成功、本机 agent 走 Unix
  socket 上报（公网地址故意写错也照样成功）、本机订阅正常时上报通过、
  本机订阅是空的时本地失败且不联系合并服务、只提供裸订阅时改报裸地址。
  按名字选节点只并选中的、不带选择字段重报不丢已存选择、
  `include: []` 清空回全部、已选名字没了在状态里标 missing、新节点
  不自动进、`--list-nodes` 列出编号名字、手动源 `include` 同样过滤。
- `python3 tests/test_v38.py`：**65/65 通过**（v3.8 安全修复：不同 host
  冒充注册被拒、同一 host 换端口更新放行、旧 agent 15 分钟无上报后换
  host 覆盖放行、只给 server_id 的注销被拒、registry/config 写后都是
  0600、token 不进日志且启动日志只打前 4 位、http 源站拉取记 warning、
  超 1MB 的订阅被拒、重定向被拒、保留/内网 IP 源站被拒、首页未鉴权只
  返回“服务正常”、token 比较走 hmac.compare_digest、REGISTER_TOKEN
  轮换（旧 token 在宽限期内可用且响应里带新 token、过期后 403、
  agent 真跑 `register.sh` 拿到新 token 并写回配置 0600；测试用
  3 秒宽限期验证机制，默认 24 小时）、每分钟 30 次限流（第 31 次
  429）、第 17 个源被拒、并行拉取顺序不变、Unix socket 0660 +
  www-data 组、handler socket 超时 30 秒、安装 tarball pin v3.9
  接线（固定 commit + release.json；sha256 校验正反向）。
- `python3 tests/test_v39.py`：**23/23 通过**（v3.9 发布 pin：真的跑一遍
  `install.sh`，印出的一键命令对着本地服务器装上；篡改过的包和错的
  哈希都验不过、什么都不装；没记 pin 时退回未经校验的 main 包并警告）。
- `python3 tests/test_install_agent.py`：**22/22 通过**（旧配置里有坏的
  合并地址和占位 token 时，用正确的命令行参数重装后保存的是新值，
  且首次上报成功；`--include "1"` 只并 1 个节点、不带参数重装保持
  选择、`--include "1-2"` 选回两个、`--include all` 清空回全部；
  v3.4 的 `agent/rotate.sh` 也装到位且可执行；v3.5 的
  `agent/uninstall-agent.sh` 也装到位且可执行）。
- `python3 tests/test_install_merger.py`：**40/40 通过**（真的
  跑一遍 `install.sh`，装完输出里有且只有一行 agent 安装命令，是
  完整的一键命令——下载 + 合并地址 + 上报密码 + `--name CC` 都已填好，
  还写了 Oracle 改 `--name Oracle` 的说明，输出里没有任何占位符，
  服务确实被 restart 了；跑完恢复干净；那行命令是粗体黄色，和
  “请保存以下信息”一样，下面的说明是中文；标题行是粗体绿色；下面
  四行说明（给 CC 的注、5 分钟上报、查看已注册、管理菜单）也都是
  粗体绿色；菜单也装好了（`/opt/sub-merge/menu.sh` + `sub` 快捷命令），
  安装输出最后提了一句管理菜单（提到一键换全部服务器凭证和卸载）；
  装完本地检查显示的是中文状态，不是 JSON；没有隧道域名时总链接带
  nginx 端口（`http://IP:8080/...`）；nginx 端口被别的程序占了或没
  有 nginx 配置时自动改成直连 TCP（`tcp:0.0.0.0:18080`，链接跟着变），
  nginx 可用时走 Unix socket；`install.sh --uninstall` 卸载干净；
  v3.6 全新安装（配置里还是 CHANGE-ME 占位密码）：安装程序在重启
  合并服务之后才读密码，印出来的总链接、状态地址、注册密钥、agent
  一键命令和二维码都是服务启动时生成的真密码，配置里也换成了真密码，
  nginx 转发用的也是真密码，输出里没有任何 CHANGE-ME；v3.9 新增发布 pin
  检查（带 pin 安装记下 release.json、一键命令装固定版本并验 SHA-256、
  `--set-release`、无效 pin 被拒且不写文件）。
- `python3 tests/test_menu.py`：**44/44 通过**（真的跑一遍
  `menu.sh`，选 1 换全部凭证——UUID 和 Trojan 密码都换了新值、订阅
  密码也换了新的 32 位字母数字、上报密码没动、其他字段没丢、sing-box
  和合并服务都重启了、nginx 用新密码重新刷了、新总链接和终端二维码
  都打印了、旧链接旧节点全部失效的提醒也在、密码明文不打印；配置检
  查失败、重启失败、合并服务重启失败都干净处理，订阅密码没换成时会
  把配置恢复回旧密码；选 2 看状态走 Unix socket，显示的是中文（和网
  页状态页一样的几行：总数、台数、每台 `[前缀] 名字：几个节点，上次
  上报几秒前`，CC 那种只并一部分显示“已选 2 / 共 3 个节点”），不是
  JSON；`--format-status` 直接喂 JSON 也一样，喂错的会干净失败；输错
  选项会重新问；没装合并服务时报错清楚；菜单六个选项（1、2、3、4、5、0）
  都是粗体黄色；没有隧道域名时新总链接带 nginx 端口
  （`http://IP:8080/...`）；选 3 一键换全部服务器凭证——本机换好、CC
  和 Oracle 被标记轮换（DD 自己不在里面），选 n 取消什么都不换；
  选 4 卸载合并服务在卸载测试里覆盖）。
- `python3 tests/test_merger_url.py`：**8/8 通过**（总链接地址的统一
  推导：TCP 模式优先、隧道域名次之、没有域名时 IP+nginx 端口
  （默认 8080、80 省略、自定义端口照用）；引号包着的 install.env
  值会去掉引号；没有地址时干净失败）。
- `python3 tests/test_rotate.py`：**19/19 通过**（真的跑一台合并服务：
  `--request-rotate-all` 把除本机外的所有源名字都标记轮换，被标记的
  源同 UUID 再上报时回 `{"rotate": true}`、没标记的没有这个字段、换了
  新 UUID 再上报后标记清除且不再回轮换、标记在合并服务重启后还在）。
- `python3 tests/test_rotate_agent.py`：**16/16 通过**（agent 的
  `rotate.sh`：UUID 和 Trojan 密码都换了新值、每个已装协议都用新 UUID
  重写、sing-box 是 restart 不是 reload、订阅重新生成、换完重新上报、
  旧新 UUID 都打印且密码明文不出现、安装脚本的 `main` 行被去掉、配置
  检查失败和重启失败都中止且不再上报；`register.sh` 收到
  `{"rotate": true}` 才调 `rotate.sh`，没有时不调，`rotate.sh` 缺失时
  只警告不报错）。
- `python3 tests/test_uninstall.py`：**28/28 通过**（`uninstall.sh`、
  菜单选项 4、`install.sh --uninstall`：退出码 0 且先打印成功信息再
  删自己、合并服务的文件和 nginx 转发都清干净、agent 的文件一个不动、
  菜单选 n 取消什么都不删；菜单选项 5 / `install.sh --uninstall-all`：
  agent 先注销再删、合并服务再删、两个都清干净、只装了一个的机器只删
  那一个不报错、菜单选 n 取消什么都不删）。
- `python3 tests/test_uninstall_agent.py`：**16/16 通过**（`agent/uninstall-agent.sh`、
  `agent/install-agent.sh --uninstall`：退出码 0、agent 的目录/配置/
  选择文件/定时器/服务都清干净、注销先调合并服务的 `/unregister`
  且用 `register.sh build-url` 拼出来的地址、注销失败也不影响卸载、
  没配置时跳过注销、合并服务的文件一个不动、什么都没装时也不报错）。
- `node --test cloudflare/test_worker.mjs`：**5/5 通过**。
- **DD 实测（2026-12-05）**：合并服务已在 DD 上跑起来，11:22
  实测 `/<TOKEN>/sub`、`/status`、`/sub.txt`、`/qr` 全都只返回
  `sing-box subscription server`——DD 上跑 agent 同步时 sing-box
  重写了 nginx 配置，把合并服务的 location 删掉了。修好后（共用
  `nginx-apply.sh`，同步后自动补回 + 上报必须收到 `{"ok": true}`）
  11:32 在 DD 上重跑 agent 安装，转发回来了：`/status` 中文页面
  正常打开，二维码也出来了。但 DD 的 agent 上报又失败（HTTP 000，
  连自己的隧道域名都连不上），`total` 还是 0。再修好后（本机走
  Unix socket 上报）需要**在 DD 上重跑一遍 agent 一键安装**，
  再在 CC、Oracle 上装 agent，然后看 `/status`：先到 3（DD 的
  3 个节点），再加 CC 和 Oracle 各自的节点数（每台实际拉到的节点数，
  以各台 `/sub/v2rayn` 为准），每台各挑一个节点测通，CC 换一次临时
  隧道域名看 5 分钟内是不是自动更新了。
- **DD 实测续（2026-12-05 11:52）**：重跑 DD agent 安装后上报失败
  `curl: (3) URL rejected: Bad hostname`，且没走 Unix socket。根因是
  `install-agent.sh` 的一个 bug：读旧配置时把命令行给的
  `--merger-url` / `--register-token` 也覆盖掉了，重装多少次都留着旧
  的坏值。已修（命令行参数永远优先，安装后打印实际用的合并地址），
  且 `register.sh` 上报前先自查本机订阅（只提供裸 `/sub` 时改报裸地址；
  本机订阅是空的时直接本地失败、不怪合并服务；合并服务在本机但 socket
  不在时明确警告；失败时打印实际走的通道和域名）。
- **终端二维码（2026-12-05，用户要求）**：安装输出的“请保存以下信息”
  下面直接印一个终端里能扫的二维码（手机对着屏幕扫就行），不只在
  “查看订阅状态”网页上有。`qr_text()` 用本仓库自己的纯标准库二维码
  编码画成 ANSI 半方块（亮白底、每行结束就复位颜色、留白 2 格），和网页上
  240px 的码是同一个矩阵；链接太长画不出来时只打印链接，不报错退出。
  重新跑一遍合并器安装就能看到。
  注意：颜色一定不能一次设到底——那样底色会顺着换行铺满整行，旁边全
  是灰白块；也不能用普通白（47），很多终端的普通白看起来就是灰色。
- **CC 实测（2026-12-05 11:41–11:52）**：CC 的订阅地址本机 curl 也只
  返回 `sing-box subscription server`。已排除的猜想：UUID 对不上（对得上）、
  配置没重载（`nginx -T` 里 UUID 有 11 处、重启过也没用）、订阅文件写坏
  （`list.txt` 是 1152 字节的真节点 base64，11:40 刚生成）。剩下没验的：
  请求没进这个 server 块（两个同端口 server 块 / `server_name`）、经过了
  代理、或 iptables 转发——`register.sh` 现在先自查本机订阅，失败原因会
  直接写出来，不用再一轮一轮猜。
