# notifier

## 用途
平台内 WebSocket 广播，主动消息推送。

## 状态
**active**

## 工具
- notifier_status() — 客户端数

## .env
无

## 限流与错误处理
- 广播失败剔除死连接

## 新鲜度口径
- category=notify；推送成功刷新 last_success_at
