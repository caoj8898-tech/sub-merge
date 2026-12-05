# sub-merge v2.0 — 三台服务器的订阅合成一个总链接

把 CC、DD、Oracle（以及以后加的任何服务器）上 40 版生成的管理员订阅，
合成一个总订阅链接，客户端只加这一条，就能看到所有服务器的节点，
都在一个组里。

## 两个版本，先选一个

|  | VPS 版（`sub_merge.py`） | Cloudflare Worker 版（`cloudflare/worker.js`）★推荐 |
|---|---|---|
| 要服务器吗 | 要，装在 DD 上常驻 | 不要，Cloudflare 免费跑 |
| 要端口吗 | 不要（默认 Unix socket，见下） | 不要，Cloudflare 托管 |
| 部署 | 传文件到 DD，`bash install.sh --nginx` | Cloudflare 后台粘贴代码 + 填两个变量，5 分钟 |
| 改源订阅 | 改 `/etc/sub-merge/config.json`，重启服务 | 改 Worker 变量 `SOURCES`，不用重新部署代码 |
| 总链接 | `https://dd.corg.cc.cd/<TOKEN>/sub` | `https://sub.你的域名/<TOKEN>/sub`（见注意） |
| 适合 | 已经有 DD 在跑、不想多一个 Cloudflare 依赖 | 不想占 VPS、不想管服务和端口 |

两个版本合并逻辑完全一样（前缀推导、去重、单源故障容错、60 秒缓存），
选哪个只是部署方式不同，总链接的格式也一样。

**Worker 版注意：** `*.workers.dev` 在大陆是打不开的，客户端在国内同步
不到。所以 Worker 一定要绑一个自己的域名（Settings -> Domains -> Custom
domain，例如 `sub.corg.cc.cd` 或 `sub.你的域名`），再用那个域名做总链接。
这点和 yt-jump 一样。另外 Worker 免费版每天 10 万次请求，每次同步最多
拉 3 条源订阅（60 秒缓存），一家几口人用远远够。

## 未知服务器怎么标识？（v2.0 补上的）

v1.0 有个缺口：只认 CC/DD/Oracle 这三个写死的名字，第 4 台不知道叫什么
就没法标识。v2.0 里源订阅**不需要名字**，只填 URL 就行，前缀按这个
顺序定，两个版本（VPS / Worker）规则完全相同：

1. 配置里写了 `prefix`，就用它（最高优先级，想叫什么叫什么）
2. 没写 `prefix`，写了 `name`，就用 `name`
3. 两个都没写，从订阅 URL 自动推导：

| 订阅 URL 长什么样 | 推导出的前缀 | 例子 |
|---|---|---|
| 域名 | 域名的第一段 | `https://dd.corg.cc.cd/<UUID>/sub` → `dd` |
| 临时隧道域名 | 子域名前 12 个字符 | `https://age-unsigned-sail-tract.trycloudflare.com/...` → `age-unsigned` |
| IP 直连 | IP 后两段 | `http://107.174.123.59:8080/<UUID>/sub` → `123.59` |
| IPv6 直连 | 最后一组 | `https://[2600:1f18::1]:8080/...` → `1` |
| URL 填错 / 读不出来 | `server-1`、`server-2`……按顺序 | — |

4. **重名自动加序号**：两台服务器推导出同一个前缀（比如两台都叫 `dd`，
   或两个 IP 后两段相同），第二台自动变成 `dd-2`，第三台 `dd-3`，
   不会再出现两个 `[dd]` 分不清。
5. `/<TOKEN>/status` 会告诉你每台实际用的前缀、是从哪推导出来的
   （`prefix` / `name` / `url-host` / `url-tunnel` / `url-ip` / `fallback`），
   看到不顺眼的就去配置里写个 `prefix` 改掉，客户端不用动。

节点改名还是老样子：`[CC] <J> VLESS-WS-TLS`、`[123.59] <J> ...`，
VMess 节点的名字在 base64 JSON 的 `ps` 字段里，也一起改。
同一个节点（服务器/端口/凭证完全相同）在两份源里出现只保留一份，
去重是在改名前按原始链接算的，不会因为前缀不同就重复。

## 端口 25900 会不会和节点冲突？（v2.0 补上的）

先说结论：**v2.0 默认已经没有端口了，不会冲突。**

v1.0 的问题你问到了点子上：25900 不是节点端口（节点端口是 sing-box /
s-ui 监听的那些），它是合并服务自己监听的 TCP 端口，客户端从来不直接
连它。但 25900 本身选得不好：

- 它落在 s-ui 的 Xray 节点端口段 **20390–29023** 里面。哪天 s-ui 分一个
  节点正好用到 25900，而合并服务先占了它，那个节点就起不来；反过来
  s-ui 先占了，合并服务就起不来。两边互相都能把对方弄坏。
- 它离 corg-panel 的 25800 只差 100，也容易看混。

v2.0 的处理，分三层：

1. **默认 Unix socket，不用 TCP 端口。** 服务监听
   `/run/sub-merge/sub-merge.sock`，nginx 用
   `proxy_pass http://unix:/run/sub-merge/sub-merge.sock;` 转发。
   本机文件系统里的一个 socket 文件，没有端口可占，sing-box / s-ui /
   nginx 的任何端口都碰不到它，节点不可能因此不通。服务本身也不改
   sing-box、s-ui、corg-panel 的任何配置，不重启任何服务。
2. **非要用 TCP 也能自动避让。** 配置里写
   `"listen": "tcp:127.0.0.1:25900"` 时，启动先试这个口；被占了就往后
   找，但 **跳过整个 s-ui 段 20390–29023**（不会从 25900 挪到 25901
   那个同样危险的口），直接去动态端口段 49152–49251 找空口，并把实际
   用的端口打印到日志里。安装脚本装之前也会先探一下，告诉你这个口
   被谁占了。
3. **只绑本机。** 就算用 TCP，也只绑 `127.0.0.1`，外网连不进来，
   不用开防火墙。

## 它怎么合

- 每台 40 版的订阅都是 base64 编码的节点列表（一行一个链接），地址形如
  `https://<隧道域名>/<UUID>/sub` 或 `http://<IP>:8080/<UUID>/sub`。
- 服务每次收到请求就去拉所有源订阅，解开 base64，逐行合并，再重新
  base64 编码后返回，60 秒缓存。
- **容错**：一台源拉不到（比如 CC 临时隧道死了），另外几台照常合并返回，
  不会整个订阅 404，状态页会标出哪台失败了。
- 只支持默认的 v2rayn 格式订阅（`/<UUID>/sub`），不要填 `/clash` 那种。

## 总链接长什么样

- VPS 版（DD + 固定隧道）：`https://dd.corg.cc.cd/<TOKEN>/sub`
- Worker 版（自定义域名）：`https://sub.你的域名/<TOKEN>/sub`

- `/<TOKEN>/sub`：合并后的 base64 订阅（客户端用的就是这个）
- `/<TOKEN>/sub.txt`：明文版，一行一个节点链接（排错用）
- `/<TOKEN>/status`：每台源拉到几个节点、用的什么前缀、哪台失败了
- `/`：状态页（不显示源订阅 URL）

TOKEN 是你自己设的一串随机字符，相当于总订阅的密码，别公开。

## VPS 版安装（在 DD 上跑，107.174.123.59）

```bash
# 1. 把 config.example.json 复制成 config.json，填好真实订阅链接和 TOKEN
#    订阅链接从每台的 cj 菜单 1（看节点）里复制，就是那条 /<UUID>/sub
#    CC 填它现在的临时隧道域名那条；DD 填 https://dd.corg.cc.cd/<UUID>/sub
#    每条源只需要 url；name/prefix 可不填（自动推导，见上）
#    config.example.json 里第 4 条是没有名字的示例源，不用就删掉
# 2. 传到 DD 的 /tmp/sub-merge/，然后：
bash install.sh            # 只装服务（Unix socket）
bash install.sh --nginx    # 再加 nginx 转发，走固定隧道 https://dd.corg.cc.cd/<TOKEN>/sub（推荐）
```

- 服务是 Python 标准库写的，无依赖，不动 sing-box、不动 s-ui、不动 corg-panel。
- 已有的 config.json 重装时不会被覆盖。源订阅地址变了（比如 CC 换了临时隧道域名）：
  编辑 `/etc/sub-merge/config.json`，再 `systemctl restart sub-merge`，客户端不用动。
- 看每台实际用的前缀：`curl -fsS --unix-socket /run/sub-merge/sub-merge.sock http://localhost/<TOKEN>/status`

## Worker 版安装（不用 VPS）

1. Cloudflare 后台 → Workers and Pages → Create → Worker，名字例如 `sub-merge` → Deploy → Edit code → 把 `cloudflare/worker.js` 的内容粘贴进去 → Deploy。
2. Settings → Variables and Secrets → 加两个变量：
   - `TOKEN` = 一串随机字符（总订阅的密码）
   - `SOURCES` = JSON 数组，例如
     `[{"name":"CC","url":"https://<try域名>.trycloudflare.com/<UUID>/sub"},{"name":"DD","url":"https://dd.corg.cc.cd/<UUID>/sub"},{"url":"http://107.174.123.59:8080/<UUID>/sub"}]`
     （最后一条没写名字，会自动推导成 `[123.59]`）
   改变量不用重新部署代码，保存就生效。
3. Settings → Domains → Custom domain，绑一个自己的域名，例如 `sub.corg.cc.cd`。
   总链接就是 `https://sub.corg.cc.cd/<TOKEN>/sub`。
   也可以用 `wrangler deploy`（`cloudflare/wrangler.toml` 已备好）代替第 1 步。

## 文件

- `sub_merge.py` — VPS 版服务
- `config.example.json` — VPS 版配置模板（不要把填了真实 UUID 的 config.json 发给别人）
- `install.sh` — VPS 版安装脚本（含可选的 nginx 转发、装前端口检查）
- `systemd/sub-merge.service` — systemd 服务（Unix socket）
- `cloudflare/worker.js` — Worker 版（和 VPS 版同逻辑）
- `cloudflare/wrangler.toml` — Worker 版 wrangler 配置
- `cloudflare/test_worker.mjs` — Worker 版本地测试
- `tests/test_merge.py` — VPS 版合并测试（模拟 CC/DD/Oracle 三份订阅 + 一台挂掉的源）
- `tests/test_v2.py` — v2.0 测试（前缀推导、重名、Unix socket、TCP 自动选口）

## 测试结果（本地模拟，2026-12-05）

- `python3 tests/test_merge.py`：**11/11 通过**。
  模拟 CC 3 个节点、DD 3 个节点（含 1 个与 CC 完全相同的重复节点）、
  Oracle 1 个节点、另 1 台源挂掉：合并后 6 个节点，名字都带了
  `[CC]/[DD]/[Oracle]` 前缀，VMess 的 `ps` 也改了，挂掉的源只在状态页
  报错、不影响合并，错 TOKEN 返回 404。
- `python3 tests/test_v2.py`：**22/22 通过**。
  前缀推导 12 例（域名 / 临时隧道 / IPv4 / IPv6 / 填错 URL / 显式 prefix
  优先 / 脏前缀清洗）、重名 `dd` → `dd-2`、`dd-3`、TCP 口被占时跳出
  s-ui 段到 49152+、Unix socket 文件存在且 `/status` 能通。
- `node --test cloudflare/test_worker.mjs`：**5/5 通过**。
  Worker 版合并 6 个节点（含 IP 推导 `[123.59]` 和隧道推导
  `[age-unsigned]`）、`/status` 标出推导来源和挂掉的源、错 TOKEN 404、
  首页不泄露源 URL、重名自动 `-2`。
- **还没在真服务器 / 真 Cloudflare 上验证**，装到 DD 或部署到 Worker 后
  需要实测一次：总链接能拉到 57 个节点（3 台 × 19 个协议，装满的话），
  每台各挑一个节点测通。
