# 本地模板辅助识别

两种索引可以分开启用。程序沿用当前帧和已有的坐标校准，不会额外截图、点击或等待。以下命令从源码根目录执行。图片和索引自行准备，仅供本机使用。生成或移走对应文件后重启进程。

## 商店

```sh
python -m tools.build_shop_templates /path/to/Stronghold-Protocol/public/assets
python -m tools.build_shop_templates /path/to/Stronghold-Protocol/public/assets --library /path/to/bank.json
```

两条命令任选其一，都会重建 `.local/shop-templates.npz`。第一条需要 `item/*.png` 和 `char/portrait/*.png`。第二条额外读取清单中的 `portraits`，路径相对于清单，图片为 180 × 360 的透明立绘。使用游戏目录中的 `charId`，同一干员可有多张图。至少包含两名干员，建议覆盖完整候选集，避免缺少相似的竞争项。

```json
{
  "portraits": [
    {"id": "char_002_amiya", "file": "portraits/amiya.png"},
    {"id": "char_003_kalts", "file": "portraits/kalts.png"}
  ]
}
```

- 新索引保留旧版本的移动端卡面和装备栏数据。旧索引可继续使用，重建后才有新的装备图标特征。
- 在已有的付费装备候选位及未排除装备的奖励位，比较透明图标叠在明暗底色上的效果。近似图标还要用同一位置的颜色或边缘复核。只能采用当前目录中唯一的 `iconId`。
- PC 干员立绘在模型、精确名字和可用的奖励盟约仍未给出候选时尝试。多个皮肤按干员归组，使用不同干员之间的分差。跳过替补和不唯一的 ID。
- `shopEvidence` 记录命中的模板类型、相关系数和分差。模板只提供身份，奖励阶段、价格、售出状态仍由原有流程读取。无法分辨时沿用原流程，可能返回空值。

## 棋盘和备战区

```sh
python -m tools.build_pose_templates /path/to/renders
```

输入目录按 `<干员名>/<任意姿态>.png` 排列。每张为 160 × 140 的透明 PNG，脚点在 (80, 119)。也可以传入一个或多个 VOD 渲染包，包含 `names`（N 行 Unicode 字符串，首列是名字）和 `bgra`（N × 140 × 160 × 4 的 uint8 数组）。输出 `.local/pose-templates.npz`，保存头肩区域的特征和遮罩。只有当前模型词表中的名字可以参与匹配。

模型先判有无单位。占用置信度至少 0.80、身份置信度低于 0.60 时，在同一张 54 × 96 裁剪上复核前五名。首选必须有模板，至少两名可比较。允许镜像和少量平移缩放，棋盘攻击姿态还可尝试轻微旋转。旋转或第四、五名需要更高的相似度和分差。不会替换已有的不同名字，也不会补出召唤物或替补。

通过复核只达到普通身份读取门槛。原始前三名保留在 `top`，`templateIdentity` 另存模型置信度、原始名字、入选名次、相似度和分差。占用、朝向、品阶和精锐标志仍由模型提供。强光可能完全遮住小人，读到名字也不代表精锐标志可用。
