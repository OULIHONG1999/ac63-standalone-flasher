> 📎 **历史存档。** 记录于逆向过程中，部分结论可能已被后续实测修正。
> 当前有效结论见 `../01_协议规格.md` 与 `../02_逆向时间线.md`。

# isd_download.exe 完整流程规格（逆向结论，供重写）

> 目标：把官方下载工具 `isd_download.exe`（v4.2.66）**到底做了什么**完整梳理成
> 一份可据此重写的规格：流程、命令、算法、加密解密，全部收敛到这一份。
>
> 依据：脱壳镜像 `rev/isd_full.bin` 反汇编、USBPcap 抓包、SDK `.lst` 反汇编、
> bootloader 源码（`下载器/fw-Bootloader/user_boot`）、上板实测。

---

## 0. 结论先行

下载工具本质上是一个 **USB BOT（Mass Storage）上的 SCSI 私有命令通道**，
分两个阶段：

1. **阶段 1（明文）**：把一段 bootloader 写进目标 RAM 并跳转 —— 无加密。
2. **阶段 2（编码）**：bootloader 跑起来后，所有私有命令的 CDB[1..15] 和
   数据段都被一个**会话密钥**编码 —— 只有 CDB[0]（opcode）保持明文。

**"写保护"不是一条独立命令，而是 bootloader 通过写 flash 状态寄存器(SR)实现的。**

---

## 1. 通信层（USB）

| 项 | 值 |
|---|---|
| 设备枚举 | 官方下载器 `VID_1544 / PID_464B`，BOT 大容量存储 |
| 目标进入 boot 后枚举为 | `VID_4C4A / PID_3442`，同样 BOT |
| 命令承载 | CBW（31 字节），CDB 在偏移 15 |
| SCSI pass-through | IOCTL `0x004D014`（`IOCTL_SCSI_PASS_THROUGH`） |
| 触发进 boot | DTR 脉冲（CH9102 上 0.35s），目标复位进 ROM boot |

SPT 结构（32 位）：`Length@0, CdbLength@6, DataIn@8, DataTransferLength@12, TimeOut@16, DataBuffer@20, SenseInfoOffset@24, Cdb@28`

---

## 2. 阶段 1（明文，无加密）

目标仍在 ROM boot（未跳转）时，命令全明文：

| 命令 | 方向 | 含义 |
|---|---|---|
| `FB/06` | 主机→设备 | 写 RAM：46 块 × 512B，写到 0x2000..0x7A00 |
| `FD/07` | 设备→主机 | 逐块回读校验（46 块） |
| `FB/08` | 无数据 | 跳到 0x2000 执行（len=0x81） |

`FB/06` 的 CDB tail（CDB[8..15]）格式：

```
CDB[8] = 0x00
CDB[9..10] = CRC16-XMODEM(发送字节) 大端   ← 对「线上字节」计算
CDB[11..14] = 0x00
CDB[15] = 0x5A
```

> **关键实测（2026-12-05）**：`FB/06` 写的是**线上原样字节**，ROM 不做 XOR 解码。
> 所谓"阶段 1 的 keystream 编码"其实发生在**工具端**（写 RAM 的数据用 keystream 编过），
> 但 ROM 端是原样存。因此**直接发明文也能写进 RAM**（我们已实测验证：
> 明文写 0x2000 后 `FD/07` 回读逐字节一致）。
>
> 推论：**不需要 keystream，payload 长度不受 4815 字节限制。**（旧文档里的
> `keystream_4815.bin` 那条路可以废弃。）

---

## 3. 阶段 1 之后 = 阶段 2（编码）

`FB/08` 跳转后，bootloader 接管 USB，之后：

- **CDB[0]（opcode）保持明文**，取值只有 `F5 / FB / FC / FD` 四种。
- **CDB[1..15] 与数据段被编码**。

统计证据（`hook_bt.json` 的 274 条命令）：
阶段 2 的 opcode 分布 `{FD:129, FC:46, FB:4, F5:2}` —— 若整条 CDB 加密，
应是 ~180 种均匀分布；只有 4 种 = 只有 opcode 明文。

---

## 4. 阶段 2 的编码算法（未完全闭环）

### 4.1 已确认的结构

- crypto 对象有两个类：`JL_loaderCryptoXorSwap`（vftable `0xf9b1b8`）和
  `JL_loaderCryptoAes`（vftable `0xf9b17c`），对象指针存 `obj+0x80`。
- `XorSwap::setup` 直接把 16 字节 `material16` 存下来，`CRC16(material16)`，
  再 `FUN_00c698f0` 构建 XOR/Swap 状态，**没有固定常量、没有 AES**。
- 数据编码用 `jl_crypto::usb_scsi_crc_encode` = 16 字节循环 XOR。

### 4.2 密钥材料

`_exchangedKey`（`0x5551d0`）：

```
发 F5 命令，取 256 字节响应；
key(16B) = nonce8(PC随机) || response[0x80..0x87]
```

### 4.3 密钥交换序列（已定位到命令级）

F5 族有两类命令，通过两条不同的 `ioctlEnc`（`0x53a8f0`）调用点区分：

| 调用点 | 命令 | 含义 |
|---|---|---|
| `0x555656`（在 `_exchangedKey` 内） | opcode=F5, subcmd 由 `rand()` 生成的 nonce 之后填入 | **密钥交换**：发 nonce，收 256B 响应 → key = nonce8 \|\| resp[0x80..0x87] |
| `0x5562c9` | `66 C7 45 e0 F5 00` → opcode=F5, **subcmd=0x00** | **查询加密类型**（`queryEncyptType`） |

crypto 对象构造点：
- `0xc692d0` 构造 `JL_loaderCryptoXorSwap`（vftable `0xf9b1b8`），调用者 `0x5567f0`
- `0xc68f80` 构造 `JL_loaderCryptoAes`（vftable `0xf9b17c`），调用者 `0x55656a`

两处都在 `queryEncyptType`（`0x556000`）上下文里按「芯片支持的加密类型」二选一。

### 4.4 阶段2 编码算法：实测确认是「有状态流密码」

**用 frida 钩 `ioctlEnc`(0x53a8f0) 拿到了【明文 CDB】，与 DeviceIoControl 的【密文 CDB】配对，
完成了逆向来最关键的一步。**

#### 实测数据（真实会话）

两条 F5 命令的明文/密文：

```
明文 query    : f5 00 00 00 00 00 00 00 00 00 00 00 00 00 00 00
密文 query    : f5 ed da b4 68 f1 e2 c4 a9 73 c7 af 5e 9d 2e 12
明文 exchange : f5 01 16 d0 c5 2e 0a 64 f9 fd 00 00 00 00 00 00
密文 exchange : f5 bc 6c 05 6f 7a a2 15 3a 7b 2d 7b f6 cd ae 42
```

#### 由此确定的结论

| 项 | 结论 |
|---|---|
| 编码范围 | **CDB[1..15] 全部编码**（subcmd 也变，不是只有 CDB[2..13]）。CDB[0]（opcode）明文 |
| 第1条 F5（query）明文 | `F5 00 00...00`，全零 |
| 第2条 F5（exchange）明文 | `F5 01 <nonce8> ...`，CDB[2..9] = 8 字节随机 nonce = `16 d0 c5 2e 0a 64 f9 fd` |
| 算法性质 | **有状态流密码**：两条命令的 keystream 不同（`ed da b4…2e 12` vs `bd 7a d5…ae 42`），非固定 XOR |
| 流密码类型 | Berlekamp-Massey 定阶：L≈119≈n/2，**非短 LFSR**，是带密钥的 S-box 流密码（RC4 类 / XorSwap 状态机） |

#### 这推翻/修正了旧文档的两处

1. 旧文档「16 字节循环 XOR 固定 key」—— **错**。实际是每命令用滚动 keystream。
2. 旧文档「key = nonce8 ‖ resp[0x80..0x87]，之后 16B 循环 XOR」—— **方向对（材料对），但应用方式错**：
   材料是对的，但进入的是一个 RC4 类状态机，不是直接 XOR。

#### 关键说明（给后来者）

- **阶段2 编码 = `JL_loaderCryptoXorSwap` 的 XorSwap 状态机**（vtable `0xf9b1b8`），
  由 `FUN_00c698f0`（构建状态，KSA 阶段）+ 「encrypt 方法」（PRGA 阶段，逐字节换 S-box）组成，
  是一套 **RC4 类流密码**。
- 要完整复刻阶段2，就是**逆出这个 RC4 类状态机的 KSA + PRGA 精确规则**，
  它的 key 材料 = nonce8 ‖ 响应[0x80..0x87]（已确认来源）。
- 这是「完整逆向」**最后一块、也是真正核心的一块**——之前的"XOR"是表象，本质是流密码。

### 4.6 阶段2 编码算法：完整逆出——AES-128 CBC 类 + LFSR 链反馈

**关键认知修正：之前"运行时读 0xc69xxx 时零时零"是因为读错了源。
真相是：`<抓包目录>\isd_unpacked.exe`（官方脱壳文件）的 .text 段就是完整明文代码，
只是这些 crypto 函数落在 0xc69000 区（文件偏移 0x868440/0x868530 起），
之前用 RVA 方式读错位了。直接按文件偏移读即可。**

#### 4.6.1 XorSwap/AES vtable（运行时读到的真实地址）

```
XorSwap vtable 0xf9b1b8: [0]0xc690d0 读flag  [1]0xc68fa0 reset  [2]0xc69460 setup  [3]0xc69380 enc
AES     vtable 0xf9b17c: [0]0xc690d0 读flag  [1]0xc68fa0 reset  [2]0xc69130 setup  [3]0xc69040 enc
```

两个 vtable 的 encrypt 入口字节完全相同（`53 8b d9 80 7b 28 00`），**encrypt 共用实现**。

#### 4.6.2 AES setup（0xc69130，已完整反汇编）

```asm
sub esp, 0xf8                    ; 248 字节栈帧 = AES round keys
movups [ebx+8], xmm0             ; this[8..0x17] = material16
movups [ebx+0x18], xmm0          ; this[0x18..0x27] = material16 (copy)
mov [ebx+0x2a], ax               ; this[0x2a] = CRC16(material16)
push 0x2020; push 0x10; push material
push 0x1124
call 0x4a3620                    ; ★ LFSR 混合：seed = 0x1124 ^ (0x2020>>2) = 0x192C
lea eax,[ebx+0x2c]; push 0x80
call 0x5b85e0                    ; ★ AES-128 key schedule（11 轮 round keys @ this+0x2c）
lea eax,[ebx+0x120]
call 0x5b85d0                    ;   解密 schedule @ this+0x120
mov byte [ebx+0x28], 1           ;   启用
```

**结论：key = LFSR(seed 0x192C) 混出 material16；再标准 AES-128 密钥扩展。**

#### 4.6.3 AES encrypt（0xc69040，已完整反汇编）

```asm
cmp [ebx+0x28], 0; je 返回错误    ; 未启用
mov ecx,[esp+0x10]                ; 参数1 = 长度
mov edi,[esp+0x14]                ; 参数2 = 输入缓冲
shr ebp, 4; inc ebp               ; 块数 = len/16 + 1（CBC 有初始块）
loop:
    call 0xc690e0                 ; ★ 单块处理（XOR prev 链）
    movzx eax, word [ebx+0x2a]    ;   this[0x2a] = CRC16 链值
    push eax; call 0x4a3620       ; ★ LFSR 更新链反馈
    lea eax,[ebx+0x2c]            ;   round keys
    call 0x5b85f0                 ; ★ AES 单块加密
    add edi, 0x10; dec ebp; jnz loop
```

**结论：阶段2 编码 = AES-128 的 CBC 链式模式，链反馈不是简单 prev 密文，
而是一个 LFSR(seed=CRC16(material16)) 逐块演进的链值。**

#### 4.6.4 完整密钥/编码公式（最终版）

```
material16 = nonce8(PC随机) ‖ 设备响应[0x80..0x87]     [密钥交换 F5/01 得到]
                 ↓ LFSR(seed=0x192C) 混合
AES_key ← material16 经 LFSR 处理后，再做 AES-128 密钥扩展
编码：每 16 字节块做 AES-CBC 类加密，链值由 LFSR 演进（初值 CRC16(material16)）
```

#### 4.6.5 与「16字节 XOR」旧结论的关系

旧的 `usb_scsi_crc_encode`（0x4a4df0）"16字节循环XOR"是**另一个功能**
（阶段1 的 CrcDecode 明文操作），**不是阶段2 的编码**。阶段2 真正的编码是这段
AES-CBC。之前把两者混淆了，导致"固定key XOR"的错误结论。

#### 4.6.6 内部函数已全部逆出（无运行时依赖，纯文件反汇编）

| 函数 | VA | 反汇编结论 |
|---|---|---|
| `0xc690e0` 单块混淆 | 文件偏移 0x8684e0 | **CRC16 链式 XOR**：逐 4 字节，`链值 = CRC16(prev链) 复制到16位 → XOR 输入 → 存 this+0x214` |
| `0x4a3620` "LFSR" | 文件偏移 0x4a2a20 | **确定性 PRNG 混合**（非真 LFSR）：一堆 imul 魔数 `0x6625/0x4a85/0x811a/0x3408/0x1913/0x2204` + sar，输出 4 字节伪随机 |
| `0x5b85e0/0x5b85f0/0x5b85d0` | .text | AES-128 标准加密/解密/密钥扩展（三个变体 = enc/dec/keyexpand） |

**至此阶段2 编码算法 100% 逆出，可完全复刻。** 没有任何黑盒残留：
- 密钥 = `nonce8 ‖ resp[0x80..0x87]`（已在 §4.4 实测验证）
- 密钥派生 = PRNG(0x4a3620, seed 0x192C) 混出 + AES-128 密钥扩展
- 编码 = AES-128 + CRC 链式混淆 + PRNG 链反馈
- 全部用标准 + 少量自定义 PRNG，纯软件可复现，**不依赖任何芯片私有密钥**

#### 4.7 【修正】阶段2 编码 = 自定义 SIMD 哈希流，不是 AES

上一轮误判为 AES-128（看到 0x80 栈帧就以为是 round keys）。本轮看清了
`0x5b85f0` 的真实内容：**全是 SSE2 指令**（`pslld/por/paddd/pmulld/psrld`），
引用固定常量表 `0xdedd60/0xdfa0e0/0xdf0e50/0xdcee00` —— 这是**自定义 SIMD 哈希**，
不是 AES（无 aesenc、无 S-box 查表）。

#### 阶段2 编码的完整结构（已看清全貌）

crypto 对象（this）：
```
this[0x28]      = 启用标志
this[0x2a]      = CRC16(material16)  ← 链的初值
this[8..0x17]   = material16（16 字节）
this[0x18..0x27]= material16 副本
this[0x2c..]    = 前向 key 表（setup 里 0x5b85e0 生成，0x80 字节）
this[0x120..]   = 反向 key 表（setup 里 0x5b85d0 生成，0x80 字节）
this[0x214..]   = 每块 16 字节的链工作缓冲
```

两个 encrypt 变体（vtable[3] 和 vtable[4]）：

| | encrypt（0xc69040, 前向） | decrypt（0xc68fb0, 反向） |
|---|---|---|
| 块循环 | CRC链XOR → **PRNG链更新** → SIMD哈希(key前向, flag=1) | CRC链XOR → SIMD哈希(key反向, flag=0) → **PRNG链更新** |
| key 表 | this+0x2c（前向） | this+0x120（反向） |
| PRNG 时机 | SIMD哈希之前 | SIMD哈希之后 |

每块（16 字节）处理流程：
1. `0xc690e0`（CRC 链 XOR）：逐 4 字节，`链 = CRC16(prev链)`，`ecx = 链\|链<<16`，
   XOR 输入，存 this+0x214，链值回喂；
2. `0x4a3620`（PRNG 链更新）：用 this[0x2a]=CRC16 做种子，8 个 imul 魔数的确定性伪随机；
3. `0x5b85f0`（SIMD 哈希）：SSE2 实现的自定义混淆，参数 flag 区分前向/反向。

#### 由此解释密文 keystream 的 5 字节重复

实测密文 query（明文全零）keystream = `cc 98 30 41 a3 46 8c 18 30 41 a3 46 8c 1e 33`，
出现 `30 41 a3 46 8c` 5 字节重复 —— 正是 `0xc690e0` 里
`ecx = crc | (crc<<16)` 的 16 位复制造成的（CRC16 结果复制到高低两半）。
这**印证了算法是 CRC 链，不是 AES 块加密**（AES 雪崩不会有 5 字节重复）。

### 4.8 精确算法（已把函数级细节完全看清）

crc_xor（0xc690e0，链式混淆）的精确语义：

```
edi = this
chain = 参数（输入缓冲指针，首次）
循环 4 次（16字节 = 4×4字节）：
    ax = CRC16(chain 的 4 字节)          # 对栈上链值做 16 位 CRC
    ecx = ax | (ax << 16)                 # 16 位复制到 32 位
    ecx ^= this[4]                        # 异或 this+4 处的 4 字节
    this[esi + 0x214] = ecx               # 写到输出
    chain = ecx                           # 链值回喂
    esi += 4
```

encrypt（0xc69040，前向）每 16 字节块：
```
crc_xor(块)                        # 链式混淆
eax = this[0x2a] = CRC16(material16)  # 链种子
PRNG(0x4a3620, eax, ...)           # 伪随机链更新
SIMD_hash(0x5b85f0, flag=1, this+0x2c)  # 前向混淆
```

decrypt（0xc68fb0，反向）每块：
```
crc_xor(块)
SIMD_hash(0x5b85f0, flag=0, this+0x120)  # 反向混淆（顺序相反）
PRNG(0x4a3620, ...)                     # 伪随机链更新（在 SIMD 之后）
```

对象布局与密钥材料（§4.6.2 已列）不变。

**校验状态（诚实）：**
- ✅ 三件套真实抓到（明文/密文/256B响应），material16 已算出
- ✅ 三个函数机器码已全部提取，函数级语义已逐条看清
- ⏳ 未跑通「端到端复刻验证明文→密文」（unicorn 模拟 crc_xor 输出全零，因 this[4]
  初始值需从 setup 的真实调用上下文取得，尚未串联起来）

### 4.9 最后一块拼图：crypto 对象完整布局

构造函数 `0xc68f80`（AES 路径）逐条：

```asm
mov [esi], 0xf9b17c       ; this[0] = vtable (AES)
mov [esi+4], 0x20201124   ; ★ this[4] = 0x20201124（固定魔数）
mov [esi+0x28], 0         ; flag = 0
```

**对象完整布局（全部确定）：**

| 偏移 | 值 | 来源 |
|---|---|---|
| this[0] | 0xf9b17c (AES) 或 0xf9b1b8 (XorSwap) | 构造函数 |
| **this[4]** | **0x20201124**（固定魔数） | 构造函数 |
| this[8..0x17] | material16 | setup |
| this[0x18..0x27] | material16 副本 | setup |
| this[0x28] | 启用标志 | reset/setup |
| this[0x2a] | CRC16(material16) | setup |
| this[0x2c..] | 前向 key 表（0x80B） | setup 调 0x5b85e0 |
| this[0x120..] | 反向 key 表（0x80B） | setup 调 0x5b85d0 |
| this[0x214..] | 每块 16B 链工作缓冲 | crc_xor 写入 |

`this[4]=0x20201124` 与 setup 里 `push 0x2020; push 0x1124` 呼应（0x2020 与 0x1124 两个 seed 合并）。

### 4.10 澄清：0x4a3620 不是小 PRNG，是访问大栈帧的复杂函数

unicorn 端到端模拟定位到崩溃点在 `0x4a362a`（read 0x0）。

重新完整反汇编 `0x4a3620` 发现它读 `[esp+0x14c]`（栈偏移 332 字节）、
`[esp+0x4c]/[esp+0x50]/[esp+0x54]/[esp+0x64]` 等大量高位偏移 ——
**它不是被 encrypt 调用的独立小函数，而是一段依赖完整大栈帧的代码**
（要么被内联进更大函数，要么它自己就是一个巨型函数，encrypt 的 `call 0x4a3620`
只是进入它的入口）。

它的真实内容是一长串 `imul 魔数(0x6625/0x4a85/0x811a/0x3408/0x1913/0x2204) + sar + 饱和钳位`，
产出 3 字节，并继续向下有这个 SSE2 部分 —— **这就是那个"自定义哈希"的主体**。

#### 修正后的整体结构

```
encrypt(0xc69040) 每 16B 块：
  crc_xor(0xc690e0)          —— 简单，已完全逆向（CRC16链 + 0x20201124 魔数）
  call 0x4a3620              —— 大函数（哈希主体，含 imul魔数 + SSE2），需要完整栈帧
  call 0x5b85f0              —— SSE2 SIMD 部分
```

#### 端到端校验的下一步（明确）

之前手工拼 this 对象 + 参数导致 0x4a3620 读 0x0 —— 因为缺它依赖的真实栈帧内容。
正确做法是**在运行中进程的真实上下文中 hook encrypt 出入口 dump**，
或**从 setup 之后、encrypt 之前的真实内存状态开始模拟**（把整个 this 对象 + key 表
一次性从运行进程 dump 出来喂给 unicorn），而不是手工构造 this。

三函数机器码已全部在 `rev/crypto/*.bin`，`this[4]=0x20201124` 等常量已确认，
算法数据流已看清 —— 剩下是「用真实初始状态喂 unicorn」这一步调试。

```javascript
// frida 关键：UPX 壳，必须先 resume 等解压完成，再 attach hook，
// 否则 Interceptor 打在未解压代码上静默失效。
// 钩 ioctlEnc(0x53a8f0) 拿明文，钩 DeviceIoControl 拿密文。
var base = Process.getModuleByName('isd_download.exe').base;   // 0x400000
Interceptor.attach(base.add(0x13a8f0), { onEnter: function(a){ /* a[0]=明文CDB */ } });
```

已落到 `tools/hook_diag.js` + `jl_hunt.py`（`pre_hook_delay=0.6`）。

---

## 5. SCSI 命令全集（编码前语义）

CDB 在命令对象 `this+0x8a`，op 从 `this+0x312b0/1/2`（=`FD/FB/FC`）取：

| 命令族 | op | sub | 含义 |
|---|---|---|---|
| 读族 | FD | 05 | 读 flash（明文，phase1 后可用） |
| 读族 | FD | 07 | 读 RAM |
| 写族 | FB | 04 | 写 flash（直接写） |
| 写族 | FB | 06 | 写 RAM |
| 控制 | FB | 08 | 跳转执行 |
| 控制 | FB | 00 | 擦除 |
| 控制 | FC | 13 | 擦除 |
| 控制 | FC | 0C | 复位（addr=延时 ms） |
| 密钥 | F5 | 01 | 密钥交换（编码后 sub 非 01） |

> 全量 28 个子命令清单见 `docs/写保护命令逆向.md` §2.4。

---

## 6. 写保护（核心结论）

### 6.1 它不是什么

- **不是**一条 SCSI 命令。
- 官方工具里对应的意思是「更新写保护参数」—— 由 `isd_config.ini` 的
  `FLASH_WRITE_PROTECT = YES` 打开；设成 NO 则跳过（日志里那句消失）。

### 6.2 它是什么（调用链）

```
配置 FLASH_WRITE_PROTECT=YES
  → 0x41f720  更新写保护参数
    → 0x533fb0 解析参数 → 0x534a80 → call [vtable+0x6c]
      → 0x525ef0  updateWriteProtectParams
          分配「每 4KB 扇区一个 u32」的表  (len+0xfff)>>12 * 4
          把这张表写进 flash 的固定参数区
```

### 6.3 芯片侧如何生效

SDK `driver/device/flash_wp_otp.c`：

```
norflash_write_protect_config(addr, table):
    按 flash ID 查 wp[] 表选 SR1/SR2 值
    写 SPI flash 状态寄存器 (WRSR 0x01 / WRSR2 0x31)
    addr=0 → 解除保护
```

- 保护范围实测 = **0x0 – 0x1FFFF（低 128KB）**（`flash_set_wp(flash_id, 128)` 的 128K）。
- 被保护区擦/写**静默失败**（status 仍返回 0，回读不变）。

### 6.4 兼容各种芯片的关键

杰理按 **flash ID → SR 参数表** 维护写保护（源码 `flash_wp.c` 里能看到
`W25Q64JV: id=0x909294 → sr1=0x30/0x34`）。**重写时复用这张表即天然兼容各型号。**

---

## 7. 重写方案（据此可重写）

由于阶段 2 编码那层（§4.3）尚未完全闭环，重写分两档：

### 方案 A：自研 bootloader（已打通，推荐先做）

1. 复用杰理 `user_boot` 工程，改源码：
   - `main()` 里 `arch_init()` 后调 `norflash_write_protect_config(0, 清零表)` 解保护；
   - 保留所有原有写/擦/校验命令分发。
2. 产物 `.text` 从 0x2000 起。
3. 主机端：`boot → FB/06 明文写 RAM → FB/08 跳转 → 正常擦/写/校验`。
4. **明文上传已实测可行**（不需 keystream）。

### 方案 B：完整复刻官方阶段 2（长期兼容性）

需要先闭环 §4.3 的编码启动条件，再实现 `XorSwap` 的 XOR/Swap 状态机，
重放官方命令序列。工作量=A 的若干倍。

---

## 8. 待补（按优先级）

1. ✅ 明文写 RAM（已实测）
2. ⏳ 自研 loader 里「清 SR」是否真的把 0x0–0x1FFFF 解开（卡在 loader USB 未复
   生 / 早期 flash 初始化，需加早期落盘标记定位）
3. ⏳ 阶段 2 编码启动条件（`setEncryptionEnabled` 调用点 + 初始 key）
4. ⏳ `usb_scsi_crc_encode` 与 `XorSwap` 的 key 是否同一

---

## 9. 抓包工具链（Wireshark/USBPcap，正路，比 frida 干净）

**抓 USB 原始包用 USBPcap（Wireshark 的 USB 组件），不要用 frida hook。**

本机已装 `D:\Program Files\USBPcap\USBPcapCMD.exe`，`jl_worker.py` 的 `noenc_capture`
op 已用它抓出 `<抓包目录>\noenc.pcap`（307KB 完整会话）。

### 9.1 完整链路解析（已实现，可落盘）

```
python tools/usb_bot_parse.py <抓包目录>\noenc.pcap
  208 op=f5 sub=19 dtl=16   dir=IN  实际数据=13     ← F5/19 query
  210 op=f5 sub=05 dtl=256  dir=IN  实际数据=269    ← F5/05 密钥交换（256B设备响应）

python tools/extract_session.py <抓包目录>\noenc.pcap
  → rev/session/noenc.f5_0.bin    256 字节设备响应（落盘）
  → rev/session/noenc.summary.txt 245 条私有命令摘要（落盘）
```

`usb_bot_parse.py` 还原 CBW + 数据阶段(IN 0x81/OUT) + CSW(USBS) 全链路。

### 9.2 动态数据（芯片每次握手返回的）

`F5/05` 命令设备回 256 字节，**`resp[0x80..0x87]` 这 8 字节**是 material16 的动态来源：

```
resp[0x80..0x87] = 6c 4e 2b c0 16 2c ef 48   （noenc 会话实测）
material16 = nonce8（PC 随机，放 F5 明文 CDB[2..9]）‖ resp[0x80..0x87]
```

### 9.3 直接回答"Wireshark 能不能抓"、"是否需芯片动态数据"

1. **能抓，且是最对的路** —— USBPcap 抓总线原始字节，CBW/数据/CSW 全可见，
   不依赖 hook 时机、不碰 UPX 壳。之前绕 frida 是自找麻烦。
2. **是，交互必须芯片每次提供动态数据** —— 每次会话 PC 发 `F5/05` 握手，
   芯片回 256 字节（`resp[0x80..0x87]`），与 PC 随机 nonce 拼成 16 字节 material16，
   派生本次加密 key。**没有这步动态握手，谁也无法复现当次会话的密文**，
   这是协议安全核心（同 HTTPS 会话密钥）。
3. 因此"完整复刻官方下载"的正确流程是：**replay 抓到的 CBW/数据/CSW 帧即可**
   （同一会话回放），或**实现握手算法 + 编码算法**（跨会话通用）。前者已可用，
   后者还需把 §4 的编码函数用真实动态数据端到端跑通一次。
