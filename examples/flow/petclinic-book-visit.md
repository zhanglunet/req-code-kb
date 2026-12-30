# 给宠物预约就诊

- 起点：`POST /owners/{ownerId}/pets/{petId}/visits/new`
- 提交：`3be767b4d6ebde5e331302c546d31a3e6884737c`

## 流程图

由 reqkb 从源码画出，提交 `3be767b4d6eb`，声明在 `src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:97`。步骤和先后来自下面的说明，读写哪些表来自调用链。实线是确定会走到的，虚线是不一定走到的。黄色的框没有查清，绿色的是数据表。条件写在步骤的话里，没有画成分支。

```mermaid
flowchart TD
  start(["接口 POST /owners/{ownerId}/pets/{petId}/visits/new"])
  n1["① 按编号找到主人。<br/>…/owner/OwnerRepository.java:60"]
  n2["② 在主人名下找到这只宠物，找不到就报错。<br/>…/owner/VisitController.java:70"]
  n3["③ 检查日期，今天和更早的都不行。<br/>…/owner/VisitController.java:100"]
  n4["④ 填写有问题就回到填写页，不保存。<br/>…/owner/VisitController.java:104"]
  n5["⑤ 把这次就诊记到宠物名下，保存。<br/>…/owner/VisitController.java:108"]
  n6["⑥ 提示“已预约”，回到主人的页面。<br/>…/owner/VisitController.java:110"]
  t0[("主人<br/>owners")]
  t1[("宠物<br/>pets")]
  t6[("就诊记录<br/>visits")]
  t3[("types")]
  start --> n1
  n1 --> n2
  n2 --> n3
  n3 --> n4
  n4 --> n5
  n5 --> n6
  n5 -->|"写"| t0
  n5 -->|"提到"| t1
  n5 -->|"提到"| t6
  n1 -->|"读"| t0
  n1 -->|"读"| t1
  n1 -->|"读"| t3
  n1 -->|"读"| t6
  classDef tableBox fill:#d9f2e6,stroke:#116149,color:#0b3d2e
  class t0,t1,t6,t3 tableBox
  classDef startBox fill:#e8eefc,stroke:#1d4ed8,color:#1e3a8a
  class start startBox
```

## 一句话说明

给某位主人的某只宠物约一次就诊，日期最早是明天。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:97-112`

## 步骤

1. 按编号找到主人。`src/main/java/org/springframework/samples/petclinic/owner/OwnerRepository.java:60`
2. 在主人名下找到这只宠物，找不到就报错。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:70-74`
3. 检查日期，今天和更早的都不行。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:100-102`
4. 填写有问题就回到填写页，不保存。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:104-106`
5. 把这次就诊记到宠物名下，保存。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:108-109`
6. 提示“已预约”，回到主人的页面。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:110-111`

## 规则和限制

- 日期默认填明天。`src/main/java/org/springframework/samples/petclinic/owner/Visit.java:50-52`
- 就诊说明必须写，最多 255 个字符。`src/main/java/org/springframework/samples/petclinic/owner/Visit.java:43-45`
- 日期空着时，这里不会拦下来。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:100`
- 主人的编号不对，或者宠物不是这位主人的，会直接报错。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:67-74`

## 用到的数据

- `owners`：主人，先读出来，最后保存。`src/main/java/org/springframework/samples/petclinic/owner/OwnerRepository.java:60` `src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:109`
- `pets`：宠物，读出来核对是不是这位主人的。`src/main/java/org/springframework/samples/petclinic/owner/OwnerRepository.java:60`
- `visits`：就诊记录，新的一条挂在宠物名下，随主人一起保存。`src/main/java/org/springframework/samples/petclinic/owner/VisitController.java:108-109` `src/main/java/org/springframework/samples/petclinic/owner/Owner.java:67-70` `src/main/java/org/springframework/samples/petclinic/owner/Pet.java:56-59`

## 没有查清的

- 新的就诊跟着主人一起保存，由框架决定写哪些表。图上只能标“提到”，看不到明确的写入。
