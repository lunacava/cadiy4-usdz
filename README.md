# cadiy4-usdz

caDIY3Dの`.cadiy4`シーンを、ARKit／AR Quick Lookで利用できるUSDZへ変換します。

![プレビュー](docs/preview.png)

`.cadiy4`ファイルを指定すると、`usdchecker --arkit`の検証を通過し、
SceneKit／RealityKitで読み込める`.usdz`を生成します。iPhoneやiPadで開いたときも、
実寸サイズで床面に配置されます。

```console
$ python3 cadiy4_to_usdz.py samples/test-shelf.cadiy4 --check
converting test-shelf.cadiy4
  18 objects, 1 source meshes, 3 materials, 18 output meshes
  skipped: annotation=2, layer=1, hidden=0, missing_mesh=0
  bounds: 0.600 x 0.519 x 0.300 m
  wrote /path/to/samples/test-shelf.usdz (98 KB)
  arkit validation: PASS
```

## 動作要件

| 項目 | 要件 |
|---|---|
| Python | 3.9以上（標準ライブラリのみ） |
| `usdcat`、`usdzip` | macOSでは`/usr/bin`に同梱されています。それ以外の環境では[OpenUSD](https://github.com/PixarAnimationStudios/OpenUSD)をインストールし、`bin/`を`PATH`へ追加してください |
| Pillow | 任意。木目テクスチャの生成にだけ使用します。未導入の場合、木材は単色表示になり、変換時に案内が表示されます |

`pxr` Pythonモジュールには依存しません。USDをテキストとして生成し、
`usdcat`／`usdzip`を外部コマンドとして呼び出してパッケージ化するため、
macOS標準のツールだけで動作します。

## 使い方

```bash
python3 cadiy4_to_usdz.py INPUT.cadiy4 [-o OUTPUT.usdz] [options]
```

| オプション | 内容 |
|---|---|
| `-o, --output` | 出力先。省略時は入力ファイルと同じ場所・名前の`.usdz`になります |
| `--list-layers` | レイヤーとオブジェクト数を表示して終了します |
| `--include-doll` | 実寸確認用の「人型」モデルを残します。通常は除外されます |
| `--skip-layer NAME` | 指定したレイヤーを除外します。複数回指定できます |
| `--no-texture` | 生成した木目を使わず、単色で出力します |
| `--merge-by-material` | 座標変換を頂点へ適用し、互換性のあるメッシュをマテリアル単位で結合します |
| `--no-recenter` | 元ファイルの原点を維持します |
| `--keep-usda` | 読みやすい`.usda`と`textures/`も出力先の横に残します |
| `--check` | 変換結果に対して`usdchecker --arkit`を実行します |

変換前にファイルのレイヤー構成を確認する例です。

```console
$ python3 cadiy4_to_usdz.py samples/test-shelf.cadiy4 --list-layers
layer                     id  vis   objects
test-shelf                 0  True  -
パイプ                      1  True  tube=8
板                         2  True  lumber=6
金具                        3  True  polygon=4
人型                        4  True  lumber=1
寸法線                      5  False dimension=1
コメント                     6  False comment=1
```

## ARで表示する

専用アプリは必要ありません。iOSにはQuick Lookが標準搭載されています。

1. 変換した`.usdz`をAirDrop、iCloud Drive、またはケーブル経由でiPhone／iPadの
   「ファイル」アプリへコピーします。
2. **「ファイル」アプリから`.usdz`を直接開きます。** Quick Lookが起動するので、
   **AR**ボタンを押して室内へ配置します。

| 生成した木目 | 単色（`--no-texture`） | 実寸での表示 |
|---|---|---|
| ![木目](docs/ar/ar-quick-look-grain.jpg) | ![単色](docs/ar/ar-quick-look-flat.jpg) | ![実寸](docs/ar/ar-quick-look-scale.jpg) |

上の画像は、変換したシーンをiPhoneのQuick Lookで表示した無加工のスクリーンショットです。
金属パイプには実際の室内照明による反射が現れ、木目は各板の長手方向へ不規則な間隔で
伸びています。ワゴンは浮いたり床へ埋まったりせず、およそ腰の高さ（0.95 m）の
実寸サイズで床面に配置されています。

これは意図した動作です。出力するモデルには`metersPerUnit = 1`を設定し、原点を
接地面の中央（`minY = 0`）へ移動しています。そのため、AR Quick Lookは検出した床へ
モデルを実寸で配置できます。このどちらかが正しくないと、変換後のモデルが床へ埋まる、
または数メートル幅に拡大される原因になります。

Quick Lookを使わず、アプリから読み込む場合は次のようにします。

```swift
// RealityKit
let entity = try await Entity(contentsOf: url)

// SceneKit
let scene = try SCNScene(url: url)

// QLPreviewControllerを使うAR Quick Look：データソースからこの項目を返す
let item = ARQuickLookPreviewItem(fileAt: url)
```

## `.cadiy4`形式

`.cadiy4`ファイルの実体はJSONです。以下は、この変換ツールが読み取るキーだけを
まとめたものです。

| キー | 内容 |
|---|---|
| `version` | フォーマットのリビジョン。このツールは`1`を対象にしています |
| `objects[]` | シーン内のオブジェクト。後述する`type`ごとに処理します |
| `layers[]` | 名前と表示状態を持つレイヤー。`objects[].layerId`から参照されます |
| `polygonMeshTable[]` | `meshId`に対応する`vertices`／`faces`。`polygon`オブジェクト間で共有されます |
| `thumbnail`、`camera`、`snaps`、`cutList` | プレビューPNG、編集用カメラ、保存した表示、加工情報。このツールでは使用しません |

各オブジェクトは`position`、`quaternion`（x, y, z, w）、`size`、`color`、
`visible`、`layerId`、`textureId`を持ちます。配置順序は
`translate * orient * scale`です。

| `type` | 処理内容 |
|---|---|
| `lumber` | `size`を外寸とする直方体として出力します |
| `tube` | ローカル±Z方向に伸びる中空パイプとして出力します。`thickness`を使って穴を開けるため、切断面も正しく見えます |
| `polygon` | `meshRef`を使い、`polygonMeshTable`からインデックス付きメッシュを取得します |
| `dimension`、`comment` | 表面を持たない注釈のため、出力しません |

### 知っておくべき2つの点

**単位が混在しています。** `polygonMeshTable`の頂点は**センチメートル**、
それ以外の値は**メートル**です。各オブジェクトの`size`とメッシュのバウンディング
ボックスを比較すると正確に100倍になることから、この換算率を判断しています。
実装は`MESH_UNITS_TO_METRES`を参照してください。

**座標系はUSDと一致しています。** 右手系、Yアップ、単位はメートルなので、
軸変換は必要ありません。すべての面は保存されている`vertexNormals`と一致するように
反時計回りで定義されているため、頂点順序もそのまま使用します。

## マテリアルとテクスチャ

`.cadiy4`には**画像データもUV座標も保存されていません**。マテリアル情報として
利用できるのは、オブジェクトごとの`color`と`textureId`だけです。
`textureId: 1`は木材、`0`はその他を示します。これらを次のように
`UsdPreviewSurface`へ変換します。

| 元データ | 変換結果 |
|---|---|
| `lumber`（`textureId: 1`） | 生成した木目、粗さ0.75、非金属 |
| `tube`（`subType: plated`） | オブジェクトの色、粗さ0.30、金属度0.85 |
| その他の`tube` | オブジェクトの色、粗さ0.45、金属度0.75 |
| `polygon`およびその他 | オブジェクトの色、粗さ0.50、金属度0.10 |

木目はファイルから取り出したものではなく、`make_wood_texture`が生成する
シームレスなプロシージャル画像です。不規則な間隔の年輪、長手方向の緩やかな揺らぎ、
細い導管、年輪が回り込む小さな節を組み合わせています。すべての周波数がタイルサイズで
割り切れるため、境界で継ぎ目が発生しません。また乱数シードを固定しているので、
同じ入力からは同じ画像が生成されます。

板材のUVはメートル単位で生成し、木目が最も長い軸に沿うよう配置します。そのため、
板の長さが変わっても年輪の物理的な間隔は一定です。1タイルの大きさは
`WOOD_TILE_METRES`（0.15 m）です。さらに、各板の位置から求めたハッシュ値でUVを
ずらすため、隣り合う板の節や年輪が同じ位置に並びません。結果は実行ごとに変化せず、
常に再現できます。

単色で出力する場合は`--no-texture`を指定してください。

## 実装上の注意

**`--merge-by-material`はジオメトリノード数とドローコールを削減します。**
各オブジェクトの座標変換を頂点へ適用し、マテリアルと頂点属性の構成が一致する
メッシュだけを結合します。`polygon`メッシュと`edgeCuts`を持つオブジェクトは
個別のまま残し、既存のメッシュデータや座標変換の扱いを変更しません。

このオプションは、数百個の部材を個別に操作する必要がない、大規模で静的なARシーンを
想定しています。結合後のUSDZでは、同じメッシュへまとめられた各部材を個別のノードとして
選択したり、別々にアニメーションさせたりすることはできません。

**ジオメトリはインスタンス化せず、オブジェクトごとに複製します。**
一見すると、`polygonMeshTable`の各メッシュを一度だけ出力し、
`instanceable = true`で参照する方が効率的です。しかし、AR Quick LookとRealityKitが
内部で使用するSceneKitのUSDZインポーターは、`class`と`def`のプロトタイプを
どちらも解決できません。その結果、インスタンスにジオメトリが設定されず、モデルの
一部が見えなくなります。`usdchecker --arkit`はこの状態でもPASSを返すため、
気づきにくい問題です。サンプルでは74部品中24部品（継手、サドルバンド、4個の
キャスター）が端末上で消えました。この規模では複製による増加は小さく、
約2万面でパッケージ後は322 KBです。

**`MaterialBindingAPI`は必須です。** `material:binding`を持つprimには
`prepend apiSchemas = ["MaterialBindingAPI"]`が必要です。指定しない場合、
`usdchecker --arkit`の検証に失敗します。

**`inputs:varname`は`string`でなければなりません。**
`UsdPrimvarReader_float2`では、古いUSDのサンプルで使われる`token`型を
ARKitバリデーターが拒否します。

## 出力を検証する

`--check`はスキーマへの適合を検証します。ただし、前述したインスタンス化の問題は
スキーマ検証だけでは検出できません。実際にジオメトリがAppleのローダーへ渡っているか、
次のように数を確認できます。

```swift
import SceneKit
let scene = try SCNScene(url: URL(fileURLWithPath: "test-shelf.usdz"))
var nodes = 0, withGeometry = 0
func walk(_ n: SCNNode) {
    nodes += 1
    if n.geometry != nil { withGeometry += 1 }
    n.childNodes.forEach(walk)
}
walk(scene.rootNode)
print(nodes, withGeometry)          // withGeometryは出力メッシュ数と一致する必要がある
let (mn, mx) = scene.rootNode.boundingBox
print(mx.y - mn.y, mn.y)            // 高さはメートル単位、minY ≈ 0
```

`./verify.sh`はこの検証を実行し、ジオメトリ数が不足している場合や、モデルが床面へ
接していない場合に失敗します。端末を使わず画像で確認する場合は次を実行します。

```bash
usdrecord --imageWidth 1100 test-shelf.usdz preview.png
```

## 機能を拡張する

- **新しいオブジェクト形式** — `build_usda`のループへ分岐を追加し、
  `(points, faceVertexCounts, faceVertexIndices, st)`を返します。
  `make_box`と`make_tube`を参考にしてください。
- **実際のテクスチャ** — アセットのパスを`UsdWriter.material(texture=...)`へ渡し、
  `package_usdz`が受け取る`textures`辞書へ書き出し処理を登録します。
- **注釈** — `dimension`と`comment`には、ビルボードの生成に必要なテキスト、
  フォントサイズ、矢印の座標が含まれています。現在は表面を持たないため出力していません。
  対象の判定は`ANNOTATION_TYPES`で行います。

## ファイル構成

```text
cadiy4_to_usdz.py            変換スクリプト（単一ファイル、パッケージ化不要）
verify.sh                    サンプルを変換し、SceneKitでの読み込みを検証
samples/make_fixture.py      下記のテストデータを生成
samples/test-shelf.cadiy4    パイプ棚のテストデータ（21オブジェクト、全形式を収録）
docs/preview.png             変換結果のレンダリング画像
docs/ar/                     実機のQuick Lookスクリーンショット
```

`test-shelf.cadiy4`は**合成したテストデータ**です。caDIY3Dから出力したものではなく、
上記のフォーマット調査結果を基に`make_fixture.py`で生成しています。そのため、
第三者のモデルデータをリポジトリへ含めることなく、`lumber`、中空の`tube`、
センチメートル単位の`polygonMeshTable`を参照する`polygon`、非表示の注釈レイヤー、
`--include-doll`で切り替える人型レイヤーというすべての処理経路を検証できます。
再生成する場合は`python3 samples/make_fixture.py`を実行してください。

## 検証状況

macOS 26.5で、`samples/test-shelf.cadiy4`および実際の82オブジェクトのcaDIY3Dシーン
（一本パイプワゴン。再配布不可）を使って検証しています。`usdchecker --arkit`はPASSし、
表示対象の全オブジェクトをModelIOとSceneKitの両方で、正しい外形寸法とマテリアルを
維持したまま読み込めることを確認しています。

現在の制限事項は次のとおりです。

- 対応するリビジョンは`version: 1`だけです。その他のファイルには、このツールが
  読み取らないフィールドが含まれる可能性があります。
- 検証済みのシーンは上記の2種類だけです。未確認の`type`や`textureId`には追加対応が
  必要な場合があります。ファイルの内容は`--list-layers`で素早く確認できます。
- `dimension`と`comment`オブジェクトは描画せず、除外します。
- 変換は一方向です。USDZから`.cadiy4`へ戻す機能はありません。

## ライセンス

MITライセンスです。詳細は[LICENSE](LICENSE)を参照してください。変換スクリプト、
テストデータ生成スクリプト、および生成されたテストデータが対象です。

caDIY3Dおよび`.cadiy4`は株式会社日本マイクロシステムの製品です。同社はこの
プロジェクトとは関係ありません。このツールのフォーマット対応は公開仕様に基づくものではなく、
実際のファイルを調査した結果です。変換するモデルデータの権利は利用者に帰属します。
ただし、caDIY3Dに同梱されたサンプル設計は提供元の著作物であり、再配布の許諾は
明示されていません。そのため、このリポジトリには該当する`.cadiy4`ファイルを
収録していません。

`docs/ar/`のスクリーンショットは、caDIY3Dのサンプル設計（一本パイプワゴン）を
変換して実機で表示したものです。変換結果の資料として掲載していますが、元の設計の
権利は提供元に帰属します。この理由から、元の`.cadiy4`ファイルは意図的に
リポジトリへ含めていません。同様の表示を再現する場合は、caDIY3Dで同等のシーンを
作成するか、合成テストデータに対して`verify.sh`を実行してください。
