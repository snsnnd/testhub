# testhub-plugin-embedded

面向嵌入式最小系统（含 STM32F103C8T6 级 MCU）的 **TH v2 纯二进制协议 + 零 JSON C11 最小固件核 + C++17 四层独立网关（Binary ↔ JSON 翻译）+ TestHub (`scptest`) 插件包**。

## 架构总览

```
TestHub (scptest) / Web UI / CLI / AI MCP   （上层保持 JSON）
                │  TCP JSON-Lines IPC (Token 鉴权 + 多客户端并发共享)
                ▼
┌────────────────────────────────────────────────────────────────┐
│ th_gateway (C++17 独立网关进程, gateway/)                       │
│   Layer 4: Security (CommandPolicy + Auth) + IPC Server        │
│   Layer 3: DeviceSession (长连接 / 自动重连 / seq RPC / EVT 环) │
│   Layer 2: FrameCodec + binary_codec (增量CRC16 + Binary↔JSON) │
│   Layer 1: ITransport (TcpTransport, 支持 dual-NIC source_ip)  │
└────────────────────────────────────────────────────────────────┘
                │  TH v2 纯二进制帧（Little-Endian + CRC16-CCITT, 默认 MTU 256B）
                ▼
┌────────────────────────────────────────────────────────────────┐
│ emb_agent (C11 零 OS / 零堆 / 零 JSON / 零 %f 最小固件核)        │
│   - emb_agent_bind_int / fixed / float / bool / string / io    │
│   - 定点数 scale 传输（避免 F103 拖入 strtod / snprintf("%f")）  │
│   - 分页二进制 SYS_SCHEMA_PARAM / SYS_SCHEMA_IO                │
│   - 环形日志缓冲与主动 EMB_EVT_LOG 推送                         │
│   - PC 仿真宿主：emb_firmware_sim                               │
└────────────────────────────────────────────────────────────────┘
```

## STM32 接入示例

```c
static int32_t g_kp_fixed = 1250;  /* 1.250 (scale=1000, 零浮点) */
static int32_t g_target_spd = 100;

emb_agent_init(&g_agent, &hal, "F103C8-CAR", "0.2.0", "rev1", "CAR-01");
emb_agent_bind_fixed(&g_agent, 1, "pid.kp", "pid", "speed kp", 0,
                     1000, &g_kp_fixed, 1250, 0, 50000, on_pid_changed, NULL);
emb_agent_bind_int(&g_agent, 2, "car.target_spd", "motion", "target spd", 0,
                   &g_target_spd, 100, -500, 500, NULL, NULL);
emb_agent_bind_io(&g_agent, 1, "MOTOR_L", EMB_IO_PWM, "left motor", 0,
                  1, -1000, 1000, motor_l_read, motor_l_write, NULL);

/* 主循环非阻塞喂入 UART DMA 接收字节 */
if (n > 0) emb_agent_feed(&g_agent, rx_buf, n);
```

## 构建与测试

```powershell
# 1. 编译 C11 固件模拟器、C++17 网关与单元测试
cmake -S . -B build -A x64
cmake --build build --config Release
ctest --test-dir build -C Release --output-on-failure

# 2. 在 TestHub 环境中可编辑安装插件
uv pip install --no-deps -e .

# 3. 运行端到端联调测试（自动拉起 emb_firmware_sim + th_gateway）
uv run python -m unittest discover -s tests -p "test_*.py" -v
```
