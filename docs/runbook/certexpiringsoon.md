# CertExpiringSoon

> 级别：**P2** ｜ 通道：邮件 + 钉钉 ｜ 版本：2026-11-24

## 现象

- 表达式：`(probe_ssl_earliest_cert_expiry{job="blackbox"} - time()) / 86400 < 7`
- 含义：HTTPS 证书剩余有效期不足 7 天

## ⚠️ 当前状态：这条告警暂时不会触发

我们的 blackbox 只配了 **HTTP** 拨测目标（`http://backend:8000/...`），
没有 HTTPS 目标，所以 `probe_ssl_earliest_cert_expiry` **不存在**。

这是刻意的取舍（阶段三的目标是内网探针），但意味着：
**目前没有证书到期监控。**

### 启用方法（需人工确认后执行）

1. 在 `deploy/loki/alloy.alloy` 的 `prometheus.exporter.blackbox` 里加一条 HTTPS target：

   ```alloy
   target {
     name    = "blackbox"
     address = "https://hr.example.com/readyz"
     module  = "http_2xx"
   }
   ```

2. 域名 / 证书链要真实可达（内网自签证书需要额外配 TLS 校验跳过或 CA）。
3. 观察 `/api/v1/query?query=probe_ssl_earliest_cert_expiry` 有数据后再依赖这条告警。

## 快速定位（启用后）

```bash
echo | openssl s_client -connect hr.example.com:443 -servername hr.example.com 2>/dev/null \
  | openssl x509 -noout -enddate
```

## 处置

| 情况 | 动作 |
|---|---|
| Let's Encrypt | 确认自动续期进程（certbot / Caddy）正常 |
| 云证书 | 在控制台查看到期时间，提前申请新证书 |
| 自签 / 内网证书 | 手动更新并滚动重启 |

## 升级

- 剩余 < 48 小时 → P1（随时全站不可用）
