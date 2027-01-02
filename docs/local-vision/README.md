# 本地模板辅助识别

商店与小人可以分别启用。程序沿用当前帧和已有的坐标校准，不会额外截图、点击或等待。下列命令从源码根目录执行，建库只写 `.local/`，不会覆盖分发的文件。

程序先找 `.local/` 下的同名索引，找不到再读 [ArkHarness-static](https://github.com/ArkStrongholdRL/ArkHarness-static/pull/13) 中的 `recognition/`。源码使用 `assets/static/recognition/`，发行包使用 `static/recognition/`。两处都没有文件时沿用原流程。每个文件独立加载，本地版本优先，损坏或不支持的本地索引不会和静态包拼接。

如需停用某项，先移走相应本地索引，在 `.local/` 下创建空文件 `shop-templates.disabled` 或 `pose-templates.disabled`。移除对应标记即可恢复使用静态包。变更后重启进程。

## 商店

```sh
python -m tools.build_shop_templates /path/to/Stronghold-Protocol/public/assets
python -m tools.build_shop_templates /path/to/Stronghold-Protocol/public/assets --library /path/to/bank.json --controls /path/to/canonical --font /path/to/chinese.ttf
```

两条命令任选其一，都会重建 `.local/shop-templates.npz`。资源目录需要 `item/*.png` 和 `char/portrait/*.png`。三个可选参数可以分开提供。立绘清单只读取 `portraits`，路径相对于清单。使用游戏目录中的 `charId` 和 180 × 360 的透明立绘，同一干员可有多张图。至少包含两名干员，建议覆盖完整候选集，避免缺少相似的竞争项。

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
- PC 免费奖励可在卡面分类前匹配干员立绘，金光遮挡时再核对同一皮肤同一位置的边缘或上半脸。普通商店在模型和精确名字未给出候选时尝试立绘。按干员归组计算分差，跳过替补和不唯一的 ID。自选干员需要当前编队提供对应的商店 ID。
- `--font` 用本机中文字体渲染 PC 名条，适合金光或鼠标盖住立绘的画面。推荐与界面字形接近的思源黑体或 Noto Sans SC。已识别到奖励上浮时，名条跟随零费徽标同步移动。装备和隐藏干员也参与分差比较，只有唯一且有效的干员能通过名条返回 ID。换赛季或换字体后需要重新生成。
- `shopEvidence` 记录命中的模板类型、相关系数和分差。卡面只提供身份，价格、售出状态仍由原有流程读取。无法分辨时沿用原流程，可能返回空值。

### PC 蓝色冻结按钮皮肤

可选的 `--controls` 使用本地 VOD 控件库的 `canonical` 目录。需要 `levels/tier_1.png` 至 `levels/tier_6.png`，以及 `shop/` 下的 `level.png`、`max_level.png`、`zero_cost.png`、`empty.png`、`freeze.png` 和 `unfreeze.png`。位置在 `assets/calib/pc/slots.json` 的 `shopControls` 中校准。

只在展开的商店中复核。等级字形和 LEVEL 标题必须出现在对应位置，六级还需“已满级”。原有冻结按钮颜色读数不明时，灰色按钮、空位底纹和对齐的零费徽标一起确认奖励。普通商店需要可用按钮的独立证据。不会从干员立绘、价格或上一帧推断阶段。遇到其他主题时可省略 `--controls` 重建索引。

确认右侧三选一后跳过左侧空位，避免把鼠标指针当成装备。只有最右侧一个零费徽标时，前两格也必须匹配空位底纹才能按单张处理。发现奖励和购买前复核使用相同的布局条件。

## 棋盘和备战区

```sh
python -m tools.build_pose_templates /path/to/renders
```

输入目录按 `<干员名>/<任意姿态>.png` 排列。每张为 160 × 140 的透明 PNG，脚点在 (80, 119)。也可以传入一个或多个 VOD 渲染包，包含 `names`（N 行 Unicode 字符串，首列是名字）和 `bgra`（N × 140 × 160 × 4 的 uint8 数组）。输出 `.local/pose-templates.npz`，保存头肩区域的特征和遮罩。只有当前模型词表中的名字可以参与匹配。

读取器兼容 v1。v2 建库时先评估原窗口的有效遮罩面积，低于四分之一的姿态才试下移 24 像素。第二个窗口仍不满足门槛就丢弃。匹配时每个姿态只用建库选定的位置。小体型干员能保留可识别的局部特征，遮罩、相关系数和分差的判定标准保持一致。

模型先判有无单位。占用置信度至少 0.80、身份置信度低于 0.60 时，在同一张 54 × 96 裁剪上复核前五名。首选必须有模板，至少两名可比较。允许镜像和少量平移缩放，棋盘攻击姿态还可尝试轻微旋转。旋转或第四、五名需要更高的相似度和分差。不会替换已有的不同名字，也不会补出召唤物或替补。

通过复核只达到普通身份读取门槛。原始前三名保留在 `top`，`templateIdentity` 另存模型置信度、原始名字、入选名次、相似度和分差。占用、朝向、品阶和精锐标志仍由模型提供。强光可能完全遮住小人，读到名字也不代表精锐标志可用。

棋盘或手牌的名字由本帧模板补出、品阶与精锐的联合置信度低于 0.80 时，允许复用同格已核验的详情。先核对主模型在当前品阶、普通或精锐这一组合上的原始概率（`templateIdentity.variantSupport`），要求至少 0.80。已有详情还需通过原有的姓名、变体及适用的外观校验，并与 Core 提供的同格 ID 一致。缺少记录、来源是多个读数的融合或证据冲突时保留待补读。此路径不增加推理、设备操作或持仓缓存。
