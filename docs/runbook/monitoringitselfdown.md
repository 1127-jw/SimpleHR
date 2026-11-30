# MonitoringItselfDown

> 级别：**P0** ｜ 通道：钉钉 + 电话 ｜ 版本：2026-11-24

## 现象

- 表达式：`(time() - simplejob_synthetic_last_run_unixtime) > 600`，持续 10 分钟
- 含义：**合成监控自己停止上报了**

## 为什么必须单独有这条告警

所有其他告警都依赖「监控链路是通的」。一旦监控自己坏了：

- `SyntheticProbeFailing` **也不会有数据**——它靠同一批指标；
- Prometheus 挂了 → 一切指标告警静默；
- Alertmanager / 钉钉适配器挂了 → 告警发不出去。

所以需要一个**不依赖被监控对象**的心跳：只要时间戳停止增长就报警。
这就是 dead man's switch（死人开关）。

## 心跳是怎么产生的

```text
deploy/scripts/synthetics-loop.sh（每 300s）
  └─ scripts/ci/synthetics.py
       └─ LAST_RUN.set(time.time()) → push_to_gateway → Pushgateway
                                                              │
                              Prometheus 抓 pushgateway ◄────┘
```

关键点：**Pushgateway 会保留最后一组值**，所以循环死了以后时间戳「冻结」，
`time() - 它` 才会持续增长并触发告警。（如果指标被删除，反而永远查不到。）

## 快速定位

```bash
# 1. 心跳停了多久？
curl -s 'http://127.0.0.1:9090/api/v1/query' \
  --data-urlencode 'query=time() - simplejob_synthetic_last_run_unixtime'

# 2. 容器还在吗？在干嘛？
docker compose -f deploy/docker-compose.yml -f deploy/docker-compose.monitoring.yml ps synthetics
docker compose ... logs --tail=50 synthetics

# 3. Pushgateway 通不通？
curl -s http://127.0.0.1:9091/metrics | grep synthetic
```

可能原因（按概率）：

| 原因 | 判断 |
|---|---|
| `synthetics` 容器退出 / 反复重启 | `docker compose ps` 状态异常 |
| Pushgateway 不可达 | 脚本日志里会有「推送失败」 |
| `backend` 起不来导致 `depends_on` 卡住 | 看 backend 状态 |
| 整个监控编排没启动 | 所有容器都不在 |
| 主机时间跳变 | `timedatectl` / NTP |

## 处置

1. 先看容器状态与日志，重启对应组件
2. 如果是 Pushgateway 问题：`docker compose restart pushgateway`
3. 如果主机时间被改过，校准后等一个周期自动恢复

## 恢复标准

- `time() - simplejob_synthetic_last_run_unixtime < 600`
- 人工核对最近一次探测结果确实推上去了

## 升级

- 这就是最高级别的「监控系统故障」，**立即**按 P0 处理并同步部门负责人

## 定期验证

月度演练里**故意停掉 `synthetics` 容器 10 分钟**，确认这条告警真的会响
（见 [README.md](./README.md) 的演练清单）。
