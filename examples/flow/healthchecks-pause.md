# 暂停一个监控项

- 起点：`POST /<dynamic>checks/<uuid:code>/pause/`
- 提交：`5be35706cf0a054fab1aff4d52ec3aa1e9a97ebc`

## 流程图

由 reqkb 从源码画出，提交 `5be35706cf0a`，声明在 `hc/front/urls.py:13`。步骤和先后来自下面的说明，读写哪些表来自调用链。实线是确定会走到的，虚线是不一定走到的。黄色的框没有查清，绿色的是数据表。条件写在步骤的话里，没有画成分支。

```mermaid
flowchart TD
  start(["接口 POST /〈运行时确定〉checks/#60;uuid:code#62;/pause/"])
  ahead[["每次都先经过的公共步骤（3 个中间件）"]]
  n1["① 确认这个人已经登录。<br/>hc/front/views.py:831"]
  n2["② 找到监控项，并确认这个人能看到它。<br/>hc/front/views.py:129"]
  n3["③ 只有只读权限的，不让操作。<br/>hc/front/views.py:142"]
  n4["④ 已经是暂停状态的，直接回到详情页。<br/>hc/front/views.py:836"]
  n5["⑤ 记一条状态变化，用来统计故障时长。<br/>hc/api/models.py:665"]
  n6["⑥ 把监控项改成暂停，并清空告警时间。<br/>hc/front/views.py:842"]
  n7["⑦ 找出项目里开了定期提醒的成员。<br/>hc/accounts/models.py:520"]
  n8["⑧ 没有别的故障了，就取消这个成员的下次提醒。<br/>hc/accounts/models.py:376"]
  t6[("监控项<br/>api_check")]
  t3[("项目<br/>accounts_project")]
  t11[("用户<br/>auth_user")]
  t7[("状态变化记录<br/>api_flip")]
  t1[("项目成员<br/>accounts_member")]
  t2[("成员的提醒设置<br/>accounts_profile")]
  start --> ahead
  ahead --> n1
  n1 --> n2
  n2 --> n3
  n3 --> n4
  n4 --> n5
  n5 --> n6
  n6 --> n7
  n7 --> n8
  n6 -->|"写"| t6
  n6 -->|"提到"| t3
  n1 -->|"读"| t11
  n5 -->|"写"| t7
  n7 -->|"读"| t11
  n7 -->|"读"| t1
  n7 -->|"读"| t2
  n2 -->|"读"| t6
  n2 -->|"提到"| t3
  n2 -->|"读"| t1
  n8 -->|"读"| t6
  n8 -->|"写"| t2
  n8 -->|"读"| t3
  n8 -->|"读"| t1
  classDef tableBox fill:#d9f2e6,stroke:#116149,color:#0b3d2e
  class t6,t3,t11,t7,t1,t2 tableBox
  classDef startBox fill:#e8eefc,stroke:#1d4ed8,color:#1e3a8a
  class start startBox
```

- 公共步骤里，读：auth_user；可能读：accounts_profile；写：accounts_profile、accounts_project、api_channel、api_channel_checks、api_check、auth_user。
- 另有 1 处查不到去向的调用，像是字典、列表等自带的方法，没有画出。

## 一句话说明

有修改权限的人把一个监控项改成“暂停”，系统记下这次变化，并重新安排相关成员的故障提醒。`hc/front/views.py:833-849`

## 步骤

1. 确认这个人已经登录。`hc/front/views.py:831`
2. 找到监控项，并确认这个人能看到它。`hc/front/views.py:129-137`
3. 只有只读权限的，不让操作。`hc/front/views.py:142-143`
4. 已经是暂停状态的，直接回到详情页。`hc/front/views.py:836-837`
5. 记一条状态变化，用来统计故障时长。`hc/api/models.py:665-672`
6. 把监控项改成暂停，并清空告警时间。`hc/front/views.py:842-845`
7. 找出项目里开了定期提醒的成员。`hc/accounts/models.py:520-526`
8. 没有别的故障了，就取消这个成员的下次提醒。`hc/accounts/models.py:376-378`

## 规则和限制

- 管理员和项目的所有者一定能操作，其他人要是项目成员。`hc/front/views.py:130-137`
- 成员里“普通成员”和“管理者”能操作，“只读”的不能。`hc/accounts/models.py:651`
- 找不到监控项，或者这个人不在项目里，都显示“页面不存在”。`hc/front/views.py:129` `hc/front/views.py:136`
- 这条状态变化一开始就标成处理过。`hc/front/views.py:840` `hc/api/models.py:667-668`
- 一个成员参加了几个项目时，要这些项目都没有故障才取消提醒。`hc/accounts/models.py:206-216` `hc/accounts/models.py:372-376`
- 有时反而会安排一次提醒：别的监控项还在故障，而这个成员还没有安排过。`hc/accounts/models.py:373-375`

## 用到的数据

- `api_check`：监控项，改状态、清空两个时间。`hc/front/views.py:842-845`
- `api_flip`：状态变化记录，加一条。`hc/api/models.py:665-672`
- `accounts_profile`：成员的提醒设置，改下次提醒的时间。`hc/accounts/models.py:373-378`
- `accounts_project`：项目，用来找所有者和其他监控项。`hc/accounts/models.py:212`
- `accounts_member`：项目成员，用来判断权限和找到要通知的人。`hc/front/views.py:136`
- `auth_user`：用户，用来找到项目的所有者。`hc/accounts/models.py:520`

## 没有查清的

- 地址最前面的一段要看运行时的配置，源码里看不出来。
