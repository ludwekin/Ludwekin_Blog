---
title: "从 0 搭一套自用跨境代理，以及一次“玄学断网”的完整排障记录"
published: 2026-12-03T22:30:00
description: "从零搭建 VLESS+REALITY 与 Hysteria2 自用跨境代理的完整记录：服务器体检、REALITY 版本代差踩坑、系统代理被重置、健康检查误判自动切节点，以及最终定位到“双 WAN 出口在跳”的玄学断网真相。"
tags: [代理, 网络排障, Docker]
category: 网络
draft: false
---

> 说明：本文中的服务器 IP、域名、UUID、密钥、密码均已脱敏（用 `<SERVER_IP>` 等占位符代替），仅用于技术分享。
> 环境：腾讯云新加坡 CVM（Ubuntu 24.04）+ 本地 Ubuntu 22.04 桌面；协议为 VLESS+REALITY（TCP）与 Hysteria2（UDP）。

---

## 一、背景与目标

手头有一台新加坡的轻量云服务器（腾讯云 CVM），想把它用起来：

1. 给国内自己的电脑做一个稳定的跨境代理（个人自用）；
2. 顺便把这台机器当作后续各种小服务的宿主；
3. 要求：**只用自己这台服务器**，不接第三方机场，不要自动切到别人的备用节点。

最终形态：

```
浏览器/App
   │  系统代理 127.0.0.1:7890/7891
   ▼
mihomo（本机，规则分流）
   ├─ 国内 IP/域名 → 直连
   └─ 其余 → VLESS+REALITY(TCP 8443) 或 Hysteria2(UDP 24443) → 新加坡服务器 → 互联网
```

---

## 二、先摸清这台服务器

通过 PEM 登录（第一次试 root 失败，最后确认用户是 `ubuntu`，并且 ubuntu 可免密 sudo）：

```bash
chmod 600 key.pem
ssh -i key.pem ubuntu@<SERVER_IP>
```

体检结果（有参考意义的部分）：

| 项目 | 情况 |
|---|---|
| 系统 | Ubuntu 24.04，内核 6.8 |
| CPU | 2 vCPU（AMD EPYC 7K62） |
| 内存 | 3.6 GiB，负载几乎为 0 |
| 磁盘 | 60 GB，剩余 49 GB |
| 网络 | 出站实测可跑到 ~570 Mbps |
| 已有业务 | Docker + nginx + Certbot，80/443 上已有站点 |

顺手做了两件优化：

```bash
# 开 BBR
sudo modprobe tcp_bbr
echo tcp_bbr | sudo tee /etc/modules-load.d/bbr.conf
printf "net.core.default_qdisc=fq\nnet.ipv4.tcp_congestion_control=bbr\n" \
  | sudo tee /etc/sysctl.d/99-bbr.conf
sudo sysctl -p /etc/sysctl.d/99-bbr.conf
```

> 小科普：BBR 是 TCP 拥塞控制算法，和默认的 CUBIC 相比，对“长距离 + 丢包”的线路更友好，能把带宽用得更满、延迟更稳。它救不了线路本身，但能榨干现有管道。

---

## 三、REALITY 服务端部署

用 Docker 跑 Xray，监听 TCP 8443（80/443 已经被现有网站占用）：

```yaml
services:
  xray:
    image: ghcr.io/xtls/xray-core:25.9.11   # 注意版本，下面会讲
    container_name: xray-reality
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./config.json:/etc/xray/config.json:ro
    command: ["run", "-c", "/etc/xray/config.json"]
```

核心配置（VLESS + Vision + REALITY）：

```json
{
  "inbounds": [{
    "port": 8443,
    "protocol": "vless",
    "settings": {
      "clients": [{ "id": "<UUID>", "flow": "xtls-rprx-vision" }],
      "decryption": "none"
    },
    "streamSettings": {
      "network": "tcp",
      "security": "reality",
      "realitySettings": {
        "dest": "www.tencent.com:443",
        "serverNames": ["www.tencent.com"],
        "privateKey": "<PRIVATE_KEY>",
        "shortIds": ["<SHORT_ID>"]
      }
    }
  }],
  "outbounds": [{ "protocol": "freedom" }]
}
```

几个实战注意点：

- **伪装目标（dest/SNI）别选太烂大街的**。一开始用了 `www.microsoft.com`，新版 Xray 直接警告“会提高被封概率”，换成 `www.apple.com` 也一样报警。最后选了大陆可达、TLS1.3 正常、但被用得不多的 `www.tencent.com`。
- **8443 这种非 443 端口本身会降低隐蔽性**（Xray 也会提示），但 443 已被生产站点占用，只能取舍。
- 客户端参数（UUID / 公钥 / shortId / SNI）务必成对保存，后续排障全靠它。

---

## 四、踩坑 1：客户端与服务端的 REALITY 版本代差

本机用 mihomo 内核当客户端。第一次连接就报：

```
REALITY authentication failed
```

但同样的参数，用 Xray 官方客户端却能连上。于是做了一组对照实验：

1. 用 mihomo 连“机场给的日本 REALITY 节点” → **成功**
2. 用 mihomo 连自己服务器的 REALITY → **失败**
3. 用 Xray 客户端连自己服务器 → **成功**

结论：mihomo 本身没坏，是**新版 Xray 的 REALITY 与 mihomo 的实现不兼容**。

尝试过的方案：

| 方案 | 结果 |
|---|---|
| mihomo 升级到最新稳定版 1.19.34 | 仍失败 |
| mihomo 最新 alpha（滚动预发布） | 仍失败 |
| 服务端镜像降到 Xray 25.9.11 | **成功** |

最终把服务端镜像锁死在 `25.9.11`，并在 compose 里写死版本，避免哪天 `docker compose pull` 把 `latest` 拉上来把代理弄挂。

> 经验：**生产环境永远不要用 latest**，尤其是这种协议相关组件。版本锁定 + 备份 compose 文件，是排障时最省命的东西。

---

## 五、本机客户端：混合端口与分流

本机用 mihomo，配置核心就几行：

```yaml
mixed-port: 7891          # HTTP + SOCKS 混合端口
mode: rule
dns:
  enable: true
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
proxies:
  - name: SG-Reality
    type: vless
    server: <SERVER_IP>
    port: 8443
    uuid: <UUID>
    flow: xtls-rprx-vision
    tls: true
    servername: www.tencent.com
    client-fingerprint: chrome
    reality-opts:
      public-key: <PUBLIC_KEY>
      short-id: <SHORT_ID>
proxy-groups:
  - name: Proxy
    type: select
    proxies: [SG-Reality]
rules:
  - GEOIP,CN,DIRECT
  - MATCH,Proxy
```

配套：

- GNOME 系统代理设为 `127.0.0.1:7891`
- 终端里写 `http_proxy/https_proxy/all_proxy`
- 用 systemd **用户服务**托管，`Restart=always`，登录自启

```ini
[Service]
ExecStart=%h/.local/bin/mihomo -d %h/.config/sg-reality -f %h/.config/sg-reality/config.yaml
Restart=always
RestartSec=3
```

> 用用户服务而不是 root 系统服务：不需要 sudo、不碰网卡、不装 TUN，就是一个本地 HTTP/SOCKS 代理，干净、好卸载。

---

## 六、事故与玄学：“怎么突然没网了”

中间经历了一次本机被误还原（系统恢复），之前建的二进制、配置、systemd 服务、桌面文件全没了；服务器侧不受影响。重建之后又遇到更玄学的事：

### 现象 1：系统代理被重置成“无”

浏览器全部直连，国外网站自然打不开，看起来就像“断网”。

排查：

```bash
gsettings get org.gnome.system.proxy mode   # 返回 'none'
```

原来设置被重置了（可能是某些代理 App 的行为）。于是加了一个很土但有效的**守护脚本**：每 10 秒检查一次，如果模式变成 `none` 就改回 `manual`，并重新写入 7891。

```sh
while true; do
  mode=$(gsettings get org.gnome.system.proxy mode 2>/dev/null)
  if [ "$mode" = "'none'" ]; then
    gsettings set org.gnome.system.proxy mode 'manual'
    gsettings set org.gnome.system.proxy.http host '127.0.0.1'
    gsettings set org.gnome.system.proxy.http port 7891
    # https / socks 同理
  fi
  sleep 10
done
```

### 现象 2：健康检查误判，自动切到备用

一开始给 mihomo 配了 fallback 组：主节点连不上就切到另一个节点。结果线路只是**慢**（单请求 3–5 秒），健康检查默认超时就把它判成“挂了”，流量被切到了备用节点。

解决办法：**健康检查别再访问外网**，直接访问服务器本机的一个轻量端点。

```bash
# 服务器上放一个静态文件
echo ok | sudo tee /var/www/<站点根>/health
```

```yaml
proxy-groups:
  - name: Proxy
    type: fallback
    proxies: [SG-Reality, Backup]
    url: "http://<SERVER_IP>/health"
    interval: 120
```

> 这里还有个细节：nginx 里有一个 `server_name` 直接绑定服务器 IP 的站点，所以访问 `http://<IP>/health` 命中的是那个站点根目录，文件必须放到对应目录里，否则 404。

后来因为“不想自动切到别人的节点”，直接把备用和省心的 fallback 都去掉了，只保留自己的节点。

---

## 七、加速：上 Hysteria2

REALITY 走 TCP，在这条跨境线路上丢包时吞吐会被压得很惨。于是同一台服务器加 Hysteria2（QUIC/UDP），试图用 Brutal 拥塞控制把速度拉起来。

服务端（Docker，UDP 24443，TLS 复用现有 Let's Encrypt 证书）：

```yaml
services:
  hysteria:
    image: tobyxdd/hysteria:latest
    restart: unless-stopped
    network_mode: host
    volumes:
      - ./config.yaml:/etc/hysteria/config.yaml:ro
      - /etc/letsencrypt:/etc/letsencrypt:ro
    command: server -c /etc/hysteria/config.yaml
```

```yaml
listen: :24443
tls:
  cert: /etc/letsencrypt/live/<DOMAIN>/fullchain.pem
  key: /etc/letsencrypt/live/<DOMAIN>/privkey.pem
auth:
  type: password
  password: <PASSWORD>
bandwidth:
  up: 200 mbps
  down: 500 mbps
```

客户端（mihomo）：

```yaml
proxies:
  - name: SG-Hysteria2
    type: hysteria2
    server: <SERVER_IP>
    port: 24443
    password: <PASSWORD>
    sni: <DOMAIN>
    up: "10 Mbps"
    down: "50 Mbps"
```

### Brutal 调参的坑

Hysteria2 的 Brutal 会按你声明的带宽“硬发”，**声明过高会自伤**：

| 声明下行 | 实测 |
|---|---|
| 30 Mbps | ~20 Mbps |
| 50 Mbps | ~25 Mbps |
| 80 Mbps | 崩到 1.6 MB/s，甚至超时 |

结论：带宽参数要贴近真实链路容量，宁低勿高。

### 另一个坑：IPv6

开启 IPv6 后，国内站点被解析到 IPv6，而本机没有 IPv6 出口，日志里全是：

```
dial tcp [2407:...]:443: connect: network is unreachable
```

把 mihomo 顶层 `ipv6` 关掉即可。

---

## 八、真正的原因：双 WAN 出口在“跳”

Hysteria2 调试到一半，出现“能握手、没吞吐”的假死：10MB 只跑 117KB/s，YouTube 直接打不开。但换回 REALITY 又能用（虽然慢）。

继续挖，发现一个关键细节：**服务器日志里，客户端的来源 IP 会变**。

```text
# 服务器侧统计
11  <HOME_IP_A>
 2  <HOME_IP_B>
```

在本机直连（不走代理）连续采样出口 IP：

```bash
for i in 1..6; do curl -s https://ipinfo.io/ip; done
# <HOME_IP_A> ×5
# <HOME_IP_B> ×1   ← 变了！
```

结论：**上游路由器做了双 WAN 负载均衡**（联通 + 电信两条线按连接分流）。

这解释了一切：

- TCP 长连接在出口 IP 变化时会断，QUIC/UDP 更是直接失效（五元组变了）；
- Hysteria2 表现为“握手成功、随后卡死”；
- 网页忽快忽慢、偶发打不开；
- 换 UDP 端口没用——问题不在端口，在路径本身在变。

**这也再次印证：排障时不要只盯着服务端和客户端配置，链路层/网络路径往往才是元凶。**

解决办法（都在上游，不在服务器）：

1. 路由器把“双 WAN / 多拨 / 负载均衡”改成**主备模式**，或只启用一条线；
2. 或者停用其中一条上行链路；
3. 如果本机同时接了有线和 Wi-Fi 到两个不同网络，关掉其中一个。

出口稳定之后，再切回 Hysteria2，速度会恢复。

---

## 九、复盘：这次学到的东西

1. **版本锁定**：协议类组件（Xray / mihomo）不要追 latest，客户端和服务端要成对验证。
2. **分层排障**：先看服务端日志（有没有 `accepted`），再看客户端日志（`REALITY authentication failed` / `context deadline exceeded`），最后看链路（来源 IP、RTT、丢包）。
3. **健康检查要测“隧道本身”**，最好访问服务器本地端点，避免把“外网慢”误判成“节点挂了”。
4. **Brutal 带宽别虚标**，超发会让速度不升反降。
5. **TCP 和 UDP 的取舍**：TCP（REALITY）通用、稳，但怕丢包；UDP（Hysteria2）在丢包线路上更快，但怕 QoS 和路径切换。
6. **系统代理是全局状态**，会被各种 App 改来改去，必要时加个守护脚本兜底。
7. **用户级 systemd 服务**很适合托管这种本地代理：简单、可回滚、不污染系统。
8. **玄学问题的尽头是网络拓扑**：双 WAN、NAT、多出口，比任何配置错误都更能制造“时好时坏”。

---

## 十、附：常用命令速查

```bash
# 服务端
docker ps --filter name=xray-reality
docker logs --since 10m xray-reality
docker logs --since 10m hysteria2
ss -tlnp | grep 8443        # REALITY
ss -ulnp | grep 24443       # Hysteria2

# 客户端
systemctl --user status sg-reality
journalctl --user -u sg-reality -f

# 当前出口（走代理）
curl -x http://127.0.0.1:7891 https://ipinfo.io/ip

# 当前选中的节点（mihomo 本地管理接口）
curl -s -H 'Authorization: Bearer <SECRET>' \
  http://127.0.0.1:9090/proxies/Proxy

# 手动切换节点
curl -s -X PUT -H 'Authorization: Bearer <SECRET>' \
  -d '{"name":"SG-Reality"}' \
  http://127.0.0.1:9090/proxies/Proxy
```

---

## 结语

这套东西最终跑起来了，但真正花时间的不是“怎么配”，而是“为什么不稳定”。

如果你也在自建代理，遇到“时好时坏、能握手没速度、突然断网”，建议按这个顺序查一遍：

**系统代理是否被改 → 服务端日志是否 accept → 客户端 TLS/REALITY 报错 → 链路出口 IP 是否在变**。

大概率能少走很多弯路。
