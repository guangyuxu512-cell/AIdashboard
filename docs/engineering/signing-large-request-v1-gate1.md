# 签名服务大正文支持：Gate 1

- Feature：`hotfix/signing-large-request-v1`；基线 Green dev
  `3c781f5023d24d44607d5c88123454a5e796035f`，CI 47229798950 四项通过。
- 独立签名服务将原始平台正文上限从 64 KiB 调整为 1 MiB；编码及 HTTPS 网关请求上限同步为
  1536 KiB。设备认证、输入契约、响应和店铺 Session 边界不变。
- 使用 Python 标准库的 OpenSSL SM3 加速摘要，保留原有 JavaScript 字符串转换与签名流程。
  服务启动时检查 SM3 可用性；无支持时不启动，由现有部署脚本回滚。
- Nginx 配置升级仅接受此前原样发布的 128 KiB 签名 location；未知改动仍拒绝覆盖。
  不涉及数据库、Migration、客户端、Electron、店铺会话或其他 API。

## 验证

- `python -m pytest signing_service/tests -q -p no:cacheprovider --tb=short`：
  14 passed，1 skipped；跳过的真实设备身份集成测试需要隔离 Integration 数据库。
- 旧实现与标准 SM3 对空数据、块边界、中文、代理项及 383000 字节样本一致；旧实现生成的
  3 组固定签名样本在新实现下逐字节一致。大正文原样转发及 1 MiB 边界、超限和鉴权回归通过。
- 使用现网相同前后端镜像、隔离容器及临时 TLS 的 Nginx 传输测试通过：1398500 字节
  请求原样转发，超过 1536 KiB 返回 413 且不转发。仅模拟，无店铺或平台请求。
- 现网旧镜像的独立合成进程测得纯 Python SM3 对 383000/1048576 字节约
  5.23/12.74 秒；同一镜像运行时中的原生 SM3 约 0.0034/0.0065 秒，仅为计算耗时。
- `git diff --check` 通过。清理本机 3 个测试缓存目录被自动审批以 `blocked by policy`
  拒绝，目录保留且被 Git 忽略。

## 交接与回滚

须经独立 Gate 2、合入 dev、精确 CI 和 Main Release Gate 后，使用现有签名服务部署入口。
部署时保留前一个镜像 `siyu-signing-service:e70416df9262c252b601b316797a13ad7c70275c`
及网关配置备份。回退须同时恢复镜像和原网关配置，不改店铺数据。
生产验收应先验证旧小正文及大正文签名，再按用户授权测试指定花瓶从 4.5 折移除并加回，
核对原有商品、优惠与活动设置；真实写入及并发修改风险在生产验收前未覆盖。
