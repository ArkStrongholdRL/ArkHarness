# 在 Mac 上编译 AlphaArk 模拟器

把 `tools/alpha_rust_mac.sh` 拷到 Mac 的下载目录。脚本独立运行，默认在 `~/ArkHarness-rust` 准备源码、构建产物和验证结果。使用 Mac 原生终端，可用 `uname -m` 查看架构，Apple Silicon 应显示 `arm64`。

## 1. 准备编译环境

运行 `xcode-select -p`。如果没有开发工具，执行 `xcode-select --install` 并等安装完成。运行 `cargo --version` 和 `rustc -vV`。如果没有 Rust，已安装 Homebrew 的机器可以用 `brew install rust`，也可以按 [Rust 安装说明](https://rustup.rs/) 安装稳定版。无需安装 ArkHarness、MaaFW、Node、Python 或 Torch。

## 2. 编译和握手

```bash
cd ~/Downloads
bash alpha_rust_mac.sh build
cat ~/ArkHarness-rust/info.jsonl
```

脚本拉取 ArkHarness 当前固定的 AlphaArk 提交 `393a6cae23bc9e83455260c50568ac8325348459`，按 Cargo.lock 编译 `sh_env`，启动一个工作线程，发送 `info` 和 `quit`。正常时依次看到 `ready`、`info`、`quit`，版本为 `act3autochess@V3_1_1`。macOS 下 `rss_mb` 可以为空。此步只验证构建和通信。

## 3. 生成一个可复现的局面

```bash
cd ~/Downloads
bash alpha_rust_mac.sh sample
```

此命令包含上一步，Cargo 会复用编译缓存。首次运行会拉取 Stronghold-Protocol，应用上游的两个补丁，下载并校验 v0.3.0 运营权重和模型结构说明。固定种子为 9700000，开启战斗模拟和自选，关闭神经网络站位生成器。成功时会输出 `done: true`、`n: 1` 和文件路径。保留 `info.jsonl` 和 `sample.jsonl` 供后续核对协议。

如果已有目录版本冲突或补丁不完整，另选一个空目录重跑，原目录保留。

```bash
ALPHA_LAB="$HOME/ArkHarness-rust-clean" bash ~/Downloads/alpha_rust_mac.sh sample
```

## 4. 下一步接入 ArkHarness

可执行文件在 `~/ArkHarness-rust/alpha-ark/engine/target/release/sh_env`。保留源码和数据目录，部分表路径在编译时写入。Windows 发行包还需在 Windows 上重新构建。

当前上游 `engine/src/serve.rs` 的 `states` 从种子生成局面。实机接管需要另加导入接口。开发时另建自己的源码目录，保留脚本目录作为对照基线。

1. 对照 ArkHarness 的 `bridge/sidecar.mjs` 中的 `buildShadow`，从同一份实机快照重建 Rust Game。保留 UID、朝向、装备、召唤物、临时区、价格、盟约、部署格和敌方波次。屏幕价格已含折扣。
2. 先对比导入后的棋盘、手牌、商店、部署余量和合法动作，再接 `bridge/alpha_ark.mjs` 的 `alphaArk` 与 `alphaLayout`。分别核对候选顺序、决策结果和布阵输入。
3. 使用同一批实机快照离线比对 JS 和 Rust。上面的生成局面只用于验证上游运行环境，不能证明从任意回合接管已经可用。
