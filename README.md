# Knowledge Vault

This folder is the offline library and the local AI for this computer. The large files live in `E:\KnowledgeVault`. This OneDrive folder is the source copy.

## Start it

Double-click **`RUN.bat`**.

That starts the local servers and opens [http://127.0.0.1:8765/](http://127.0.0.1:8765/). No account and no internet are required after the files are already on the disk. The servers listen on this computer only.

If the desktop shortcut **Knowledge Vault** is there, it does the same thing.

To stop the app, Kiwix, and the Ollama process the vault started, double-click **`STOP.bat`**.

## Use the assistant

1. Open the vault with `RUN.bat`.
2. Click **Assistant**.
3. Pick a model and ask a question.

A spinner stays on screen while the model loads. The first reply can take up to a minute.

Installed chat models:

- Qwen 3.5 9B, which can also read an attached image
- Llama 3.1 8B
- Mistral Nemo 12B
- Gemma 4 12B, which can also read an attached image
- GPT-OSS 20B

Turn on **Use local sources** when the answer should come from a book or Wikipedia file on this computer. Open the cited file and read it. The model can be wrong. Medical, food, electrical, and structural answers need the original document.

Search the library from **Home** or **Library**. Search the offline encyclopedia from **Wikipedia**.

## Other launchers

| File | What it does |
|---|---|
| `RUN.bat` | Starts the servers and opens the page |
| `START.bat` | Same as `RUN.bat` |
| `STOP.bat` | Stops the vault |
| `KIWIX.bat` | Opens the Kiwix desktop reader |
| `RESUME.bat` | Continues unfinished downloads |
| `REPAIR.bat` | Rebuilds the Python environment and the search index. Books, models, and chats stay. |
| `VERIFY.bat` | Checks the local app |
| `BACKUP.bat` | Copies the vault to a folder you choose |
| `RESTORE.bat` | Copies a backup back. It does not delete files. |
| `SETUP.bat` | Runs the full installer again. Finished downloads are kept. |

A slower chat that uses the processor instead of the graphics card is `E:\KnowledgeVault\portable\Windows\START-LLAMA.bat`. It opens [http://127.0.0.1:8089/](http://127.0.0.1:8089/). Close that window to stop it.

## Where things are

- App: [http://127.0.0.1:8765/](http://127.0.0.1:8765/)
- Kiwix: [http://127.0.0.1:8081/](http://127.0.0.1:8081/)
- Vault files: `E:\KnowledgeVault`
- Progress and failed downloads: `PROGRESS.md`

The host state is in `PROGRESS.md`. Phone, tablet, and laptop packs are prepared and have not been tested on a device. A few downloads failed or were skipped; that file lists them.

## If the page will not open

1. Run `RUN.bat` again.
2. If it still fails, run `REPAIR.bat`, then `RUN.bat`.
3. Kiwix can still be opened with `KIWIX.bat` if the custom page is down.
4. Ollama can still be opened from the Start menu. It does not need an OpenAI account.

## Backup

`BACKUP.bat` asks for a folder and copies the vault. Keep a second copy on a disk that is not plugged in all the time. Essential paper books are still worth keeping; notes are in `docs\PAPER_BOOKS.md`.
