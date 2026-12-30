# 给别人发私信

- 起点：`POST /send_message/<recipient>`
- 提交：`a975ef64864354867c88e0ed3a17ba7d17dca752`

## 流程图

由 reqkb 从源码画出，提交 `a975ef648643`，声明在 `app/main/routes.py:181`。步骤和先后来自下面的说明，读写哪些表来自调用链。实线是确定会走到的，虚线是不一定走到的。黄色的框没有查清，绿色的是数据表。条件写在步骤的话里，没有画成分支。

```mermaid
flowchart TD
  start(["接口 POST /send_message/#60;recipient#62;"])
  n1["① 确认发信人已经登录。<br/>app/main/routes.py:182"]
  n2["② 按用户名找到收信人。<br/>app/main/routes.py:184"]
  n3["③ 检查填写的内容，合格就存下私信。<br/>app/main/routes.py:186"]
  n4["④ 数一数收信人有多少条没读的私信。<br/>app/models.py:195"]
  n5["⑤ 换掉收信人原来的未读数通知。<br/>app/models.py:203"]
  n6["⑥ 提示“已发送”，回到收信人的主页。<br/>app/main/routes.py:193"]
  t5[("用户<br/>user")]
  t1[("私信<br/>message")]
  t2[("通知<br/>notification")]
  start --> n1
  n1 --> n2
  n2 --> n3
  n3 --> n4
  n4 --> n5
  n5 --> n6
  n2 -->|"读"| t5
  n3 -->|"写"| t1
  n5 -->|"写"| t2
  n4 -->|"读"| t1
  classDef tableBox fill:#d9f2e6,stroke:#116149,color:#0b3d2e
  class t5,t1,t2 tableBox
  classDef startBox fill:#e8eefc,stroke:#1d4ed8,color:#1e3a8a
  class start startBox
```

## 一句话说明

登录的用户给另一个用户发一条私信，对方的未读数会跟着更新。`app/main/routes.py:184-192`

## 步骤

1. 确认发信人已经登录。`app/main/routes.py:182`
2. 按用户名找到收信人。`app/main/routes.py:184`
3. 检查填写的内容，合格就存下私信。`app/main/routes.py:186-189`
4. 数一数收信人有多少条没读的私信。`app/models.py:195-200`
5. 换掉收信人原来的未读数通知。`app/models.py:203-206`
6. 提示“已发送”，回到收信人的主页。`app/main/routes.py:193-194`

## 规则和限制

- 没有这个收信人时，显示“页面不存在”。`app/main/routes.py:184`
- 内容不合格时不保存，重新显示填写页。`app/main/routes.py:186` `app/main/routes.py:195-196`
- 上次看私信之后收到的才算没读。从来没看过的，全部算没读。`app/models.py:196-198`
- 未读数的通知只留最新的一条，旧的会删掉。`app/models.py:203-206`

## 用到的数据

- `message`：私信，加一条，再数出没读的。`app/main/routes.py:187-189` `app/models.py:197-200`
- `notification`：通知，删掉旧的未读数，写入新的。`app/models.py:203-206`
- `user`：用户，用来找收信人。`app/main/routes.py:184`

## 没有查清的

- 私信最长能写多少字：规则在表单的定义里，不在这条调用链上。
