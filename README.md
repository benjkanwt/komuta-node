# hostly-chain：Hostly 链式节点镜像源码

同一 Hostly 容器里跑两个节点，德国直出保持不变，新增台湾链式出口：

```
客户端 ──TLS──> Hostly 反代（TLS 在此终结）──明文 WS──> 容器 $PORT
                                                          │
                                              ws_router.py 按 WS path 分流
                                          ┌───────────────┴───────────────┐
                                   DE path → 127.0.0.1:10001      TW path → 127.0.0.1:10002
                                          vless-de                       vless-tw
                                              │                              │
                                          direct（德国直出）      IPv6 目标 → wg-getip（内层 WG，台北，纯 IPv6）
                                                                  │            detour ↓
                                                                  │        wg-route64（外层 WG，法兰克福）
                                                                  IPv4 目标 → direct（德国直出，不黑洞）
```

为什么需要 `ws_router.py`：sing-box 两个 WS 入站不能同端口靠 path 区分，而
Hostly 只暴露一个 `$PORT`。路由器只看 WS 升级请求行的 path，把原始字节流
转发给对应的 loopback 入站，不解析 WS 帧、不记录 path/请求头，未知 path 回 404。
TLS 由 Hostly 反代终结，容器内全程明文 WS，与现德国节点一致。

**镜像内不硬编码任何私钥/uuid/path**，全部运行时 env 注入；
`gen_config.py` 生成 `config.json`（0600）后 `entrypoint.sh` 先
`sing-box check`、起路由器、再 `exec sing-box run`（PID 1）。

## 文件

| 文件 | 说明 |
|---|---|
| `Dockerfile` | 多阶段：下载 sing-box 官方 release（版本钉死 `1.14.3`，与本地验证二进制一致）→ debian-slim + python3 运行时，非 root |
| `entrypoint.sh` | env 生成配置 → check → 起路由器 → exec sing-box；`DRY_RUN=1` 只生成+校验 |
| `gen_config.py` | env → config.json，含全部校验（报错只报变量名，不报值） |
| `ws_router.py` | 按 WS path 分流到两个 loopback 入站 |
| `config.template.json` | 生成配置的结构模板（`${ENV}` 占位，仅供阅读，运行时以 `gen_config.py` 为准） |
| `.github/workflows/build-image.yml` | 仅 `workflow_dispatch` 手动触发 + tag 输入，推 `ghcr.io/benjkanwt/komuta-node:<tag>`；拒绝 `latest`，push 不触发 |
| `tests/router_smoke.py` | 路由器分流冒烟测试（无真实凭据） |

## 路由与 DNS 策略

- **德国入口**：全部 `direct`，与现节点一致。域名目标经 direct 的
  `domain_resolver` 以 `ipv4_only` 解析（容器直出是 IPv4）；客户端经此节点
  发的 AAAA 查询回空 NOERROR（`predefined` 动作），等效旧 Node 行为。
- **台湾入口**：域名目标先走 route `resolve` 动作，经台湾 DoH
  （`dns-tw`，Google IPv6 解析器、detour 内层隧道）以 `prefer_ipv6` 解析——
  双栈域名优先拿到 AAAA，随后 `ip_cidr` 规则分流（`ip_version` 在 resolve 后不匹配，2026-12-16 实测）：IPv6 → 内层隧道
  （台湾出口），IPv4 → `direct`（纯 v4 目标德国直出，不黑洞）。字面 IP
  目标同理按版本分流。客户端经台湾节点发的 DNS 查询由 `dns.rules` 按
  inbound 选 `dns-tw`（A/AAAA 都从台湾答，客户端栈优先 AAAA 后进隧道）。
- **不用 fakeip 的原因**：服务端 fakeip 只对「客户端把 DNS 查询发进隧道」
  的情形有效；Clash 域名模式等客户端直接送域名时帮不上忙。remote DoH +
  route `resolve prefer_ipv6` 在路由层保证 AAAA 优先，对所有客户端一致，
  且 DNS 答案按台湾地理位置返回。
- **内层 endpoint 域名解析防死循环**：原假设 GetIP endpoint 是纯 AAAA
  域名、握手 detour 外层隧道；2026-12-16 实查台北 endpoint 只有 A
  记录、无 AAAA，现行部署 `WG_INNER_DETOUR=direct` +
  `WG_INNER_RESOLVER_STRATEGY=ipv4_only` 直连拨号，Route64 外层未实际
  承载（env 切回 `wg-route64`/`ipv6_only` 即恢复链式）。endpoint 解析
  绝不经 `dns-tw`，防死循环。
- **外层 endpoint 钉 IPv4**：`WG_OUTER_ENDPOINT_HOST` 必须是 IPv4 字面量，
  生成器会拒绝主机名——避免链路启动前依赖 DNS、或解析到容器拨不通的 AAAA。
  Route64 若只给域名，部署前先解析出 IPv4 填入；其 IP 变更时改 env 重启。
- sing-box 1.14 已移除 DNS rule action 的 `strategy` 字段，故地址族偏好
  放在 route `resolve` / `domain_resolver`（现行字段），无弃用警告。

WG 参数：外层 MTU 1420、内层 MTU 1280、两层 keepalive 25、两层
`allowed_ips ::/0`（内层 endpoint 是 IPv6 地址，须经外层承载）。

## 环境变量

必填：

| env | 来源 |
|---|---|
| `DE_UUID` / `DE_WS_PATH` | `~/workspace/credentials/hostly_vless_params`（现德国节点，不变） |
| `TW_UUID` / `TW_WS_PATH` | `~/workspace/credentials/hostly_chain_params`（新生成，台湾节点） |
| `WG_OUTER_PRIVATE_KEY` | Route64 配置 `[Interface] PrivateKey` |
| `WG_OUTER_ADDRESS` | Route64 `[Interface] Address`（多个地址逗号连接） |
| `WG_OUTER_PEER_PUBLIC_KEY` | Route64 `[Peer] PublicKey` |
| `WG_OUTER_ENDPOINT_HOST` | Route64 endpoint 解析后钉死的 **IPv4 字面量** |
| `WG_OUTER_ENDPOINT_PORT` | Route64 endpoint 端口 |
| `WG_INNER_PRIVATE_KEY` | `getip_wg_taipei.conf` `[Interface] PrivateKey` |
| `WG_INNER_ADDRESS` | 同上 `[Interface] Address`（IPv6 /128） |
| `WG_INNER_PEER_PUBLIC_KEY` | 同上 `[Peer] PublicKey` |
| `WG_INNER_ENDPOINT_HOST` | 同上 `[Peer] Endpoint` 的主机名部分 |
| `WG_INNER_ENDPOINT_PORT` | 同上 `[Peer] Endpoint` 的端口部分 |

可选（有默认值）：`PORT=8080`（Hostly 注入）、
`WG_OUTER_PEER_PRESHARED_KEY` / `WG_INNER_PEER_PRESHARED_KEY`（配置里有
PresharedKey 才填）、`WG_OUTER_MTU=1420`、`WG_INNER_MTU=1280`、
`WG_KEEPALIVE=25`、`INTERNAL_DE_PORT=10001`、`INTERNAL_TW_PORT=10002`、
`DNS_DIRECT_SERVER=8.8.8.8`、`DNS_TW_SERVER=2001:4860:4860::8888`、
`LOG_LEVEL=info`、`CONFIG_PATH=/tmp/sing-box-config.json`。

## 部署步骤（2026-12-16 已落地 chain-v3，台湾出口实测通）

1. 本目录源码推到 GitHub 仓库（komuta-node 仓库根目录替换旧 Node 版源码；
   旧快照另行保留）。**注意 workflow 只手动触发，push 不会构建。**
2. GitHub Actions 手动运行 `build-image`，tag 填新版本号（如 `chain-v1`）。
   构建推 `ghcr.io/benjkanwt/komuta-node:chain-v1`，`:latest` 不动。
3. Hostly 服务：镜像改到新 tag，按上表填全部必填 env，`PORT` 保持 8080，
   重启/resume 服务（免费档额度重置后需手动 resume）。
4. 验证顺序：先测德国节点出口/速度与现网一致（不变性），再把台湾节点
   （新 uuid/path，域名同现 Hostly 域名）加入订阅包，测 IPv6 出口为台湾、
   纯 IPv4 目标仍通（德国出口）。
5. 观察一轮日志：两层 WG 握手成功、无反复重连；台湾节点速度与 MTU 1280
   下的大包/QUIC 表现。

## 回滚

Hostly 镜像改回 `ghcr.io/benjkanwt/komuta-node:latest` 并重启即可回到现
纯 Node 德国节点（env 可留着不删，旧镜像不读）。台湾节点从订阅包移除。

## 本地验证（已做）

```sh
# 用真实 DE/TW/GetIP 参数 + 外层占位参数（Route64 未就绪）干跑：
DRY_RUN=1 SING_BOX_BIN=~/workspace/free-nodes/bin/sing-box ./entrypoint.sh
python3 tests/router_smoke.py
```

结果：`sing-box check`（1.14.3）通过且无弃用警告；entrypoint 真跑时
DE/TW 两条 path 的 WS 升级均回 101、未知 path 回 404；缺 env、外层填
主机名、两 path 相同均被生成器拒绝。未验：两层 WG 真实握手与台湾出口
（等 Route64 配置 + Hostly 部署后实测）。
