# SkillHub 原生模型程序

在專案的 `native/` 資料夾執行。兩支程序只向 127.0.0.1:18770 領取各自獲准的工作。先由 `ops/keys.py` 在家目錄下的 `.config/skillhub-local/` 建立 `embed.token` 和 `decide.token`，僅本帳戶可讀寫。不要在指令列輸入憑證。無須開啟額外的模型連接埠。

- embed：EmbeddingGemma，以 CPU、FP32 產生 768 維向量。
- decide：Perplexity pplx-decider-flash，經 ippon 函式庫以 MLX 在 Apple GPU 推論，因此需要 Apple Silicon 的 Mac。

```bash
cd native
bash start.sh
tail -n 4 cache/{embed,decide}.worker.log
bash stop.sh
```

啟動或停止也能只指定 embed 或 decide。啟動訊息只表示已送出要求，等日誌出現本次 loaded 才表示模型可用。每次啟動都會重驗權重 SHA256。一次只領一個租約，逾期不送回結果。停止時尚未完成的工作由 Hub 依租約與世代處理。啟動程序會脫離終端機，未設定開機登入自動啟動。重開機後先啟 Hub 再執行 start.sh。

## 建立環境與取得權重

```bash
cd native
for k in embed decide; do
  uv sync --project "$k" --locked --python 3.12
  uv pip check --python "$k/.venv/bin/python"
done
mkdir -p proof
source env.sh
embed/.venv/bin/python fetch.py
embed/.venv/bin/python -c 'from engines import verify; verify("embed"); verify("decide")'
```

fetch.py 以 HTTPS 從 Hugging Face 下載固定修訂版，逐檔核對官方 Git blob 或 LFS SHA256，並檢查模型卡的授權欄位為 apache-2.0。它在結束時把雜湊寫入 `proof/checksums.json`，所以要先建立 `proof/` 資料夾。權重存放在 `native/cache/`，虛擬環境在各自的 `.venv/`，兩者都不進版控；`proof/` 的內容由本機產生，也不要提交。下載與環境建立需要連線，之後的推論不需要。

models.lock.json 記錄每個模型的修訂版、各檔 SHA256、套件版本、運算精度與提示格式，兩個 uv.lock 收錄套件來源與雜湊。`engines.verify` 啟動時核對這些資料，快取多出或缺少檔案都會拒絕載入。seal.py 是建立鎖檔時一次性使用的維護工具，日常啟動不會更新鎖檔。

## 模型

| 角色 | 模型 | 授權 |
| --- | --- | --- |
| embed | [google/embeddinggemma-2](https://huggingface.co/google/embeddinggemma-2) | 模型卡標示 Apache-2.0，見 [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) |
| decide | [perplexity-ai/pplx-decider-flash-v1.3](https://huggingface.co/perplexity-ai/pplx-decider-flash-v1.3) | 模型卡標示 Apache-2.0，見 [LICENSE](https://huggingface.co/perplexity-ai/pplx-decider-flash-v1.3/blob/main/LICENSE) |

授權以各模型頁面為準，使用前請自行確認。

## 離線恢復與無推論檢查

以下從專案根目錄執行。檢查只讀取健康回應、行程、日誌和檔案，不向模型送題。若 Worker 本來就在運作，仍可能自行領取佇列中的既有工作。

```bash
curl --noproxy '*' -fsS --max-time 3 http://127.0.0.1:18770/readyz
(
  cd native || exit 1
  for k in embed decide; do
    ps -p "$(cat "cache/$k.pid")" -o pid,etime,state,command
    tail -n 4 "cache/$k.worker.log"
    stat -f '%Su %Sp %N' "$HOME/.config/skillhub-local/$k.token"
  done
  source env.sh
  sandbox-exec -p '(version 1)(allow default)(deny network-outbound)' embed/.venv/bin/python -B -c 'from engines import verify; print(verify("embed"), verify("decide"))'
)
```

- **判讀**　readyz 的 ok 只代表 Hub 就緒。逐一核對行程命令含本專案的 worker.py 和正確角色，日誌的 loaded 必須對應這次啟動，不能只看舊紀錄。憑證檔應由本帳戶持有，權限 600。verify 只比對設定識別碼、兩份 uv.lock 與模型目錄完整性，不載入權重。這些檢查無法證明新工作一定成功。
- **重開機後**　先讓容器引擎就緒，核對既有映像與資料卷，依 [ops/README.md](../ops/README.md) 恢復 Hub。既有容器若只是停止，可用 `ops/run.sh start hub`。等 readyz 正常，再檢查原生行程。需要恢復時才執行 `bash native/start.sh`，啟動會載入模型，兩者會領取工作。
- **睡眠前後**　有安排的維護先暫緩新工作，讓進行中的工作結束。喚醒後查看時鐘、Hub 和兩個行程。連線中斷時 Worker 會以 1、2、4、8、15 秒退避，之後最多每 15 秒重試。若多次 retry，檢查本機連接埠、憑證檔權限和 Hub 版本。
- **單一 Worker 退出**　先比對 PID、實際命令和最近錯誤。若核驗不符，保留現場，從相同版本的快取復原後重驗。不要重寫鎖檔來消除差異。確認程序已退出後，以 `bash native/start.sh embed` 或 `bash native/start.sh decide` 單獨啟動。不要刪除 guard、共用憑證或強制結束其他程序。
- **租約過期**　每次領件有效 120 秒，前景查詢另有較短等候預算。Worker 於推論前後檢查期限，過期時記錄 expired_before 或 expired_after 並丟棄結果。Hub 也核對租約、世代、輸入雜湊及模型設定。醒來後不沿用舊租約手動補交。Hub 處理過期工作時，前景工作失敗，背景索引未滿三次領件可重新排隊，達上限後標為失敗，由管理者核對當前版本後才重建。
- **強制離線**　env.sh 只禁止模型函式庫連線抓取，無法阻止一般網路工具。上方 sandbox-exec 只約束核驗子程序。缺少本地檔案時停在降級模式。請勿用 ops/probe.py 代替無推論檢查，它會實際推論。

## 已知限制

decide 使用的 ippon 函式庫（0.3.10）在每次載入決策模型時，會向其供應商 sqwish.ai 送出一筆匿名使用事件。依其原始碼，內容含各項版本、晶片、記憶體、安裝方式、模型別名、載入時間與一組隨機的安裝 ID，不含提示內容。函式庫沒有文件載明的關閉方式。embed 不使用 ippon。詳見[根目錄 README](../README.md) 的已知限制。
