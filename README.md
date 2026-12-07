# desktop-mcp

Локальный MCP-сервер для Windows (`stdio`), позволяющий ИИ-агенту считывать экран и управлять компьютером.

## Возможности (47 инструментов)

- **Пакетное выполнение, запуск программ и быстрое чтение экрана**:
  - `desktop_ensure_window` — идемпотентно находит или запускает приложение/URL, ждёт окно, раскладывает рядом с чатом и сразу возвращает `hwnd` + `desktop_window_state` за **1 вызов**.
  - `desktop_list_apps` / `desktop_launch_app` — поиск и мгновенный запуск установленных/открытых приложений Windows (`App Paths` + Меню «Пуск») без `Win+R`.
  - `desktop_window_state` — компактный снимок состояния окна за 1 вызов (`focused_element`, фильтрованное без дублей дерево UIA `[0] ... @ x,y` с тайм-бюджетом и защитой от `COMError`, опционально OCR).
  - `desktop_batch` — выполняет до 50 шагов за **один вызов MCP** с замером `elapsed_ms`, переменными между шагами (`save_as`, `$last_hwnd`, `$last_dialog`, `$last_x + N`), смещениями `offset_x/y`, плоскими регионами `left/top/width/height`, отсечением шапки окна/браузера (`content_only=true`, `exclude_top_px`), алиасами параметров (`start_x/end_x`, `delta`/`amount`+`direction`), условиями (`if_text_exists`, `if_window_exists`), `optional: true`, `retries`, `capture_region` / `grid=true` и структурированным JSON при ошибке шага (`ok: false`, `failed_step`, `error`, частичные `results`).
  - `desktop_macro` — сохранение и запуск переиспользуемых параметризованных макросов (`${param}`) поверх `desktop_batch`.
  - `desktop_get_logs` — чтение последних записей ротируемого лога сервера (`~/.desktop_mcp/server.log`) с фильтром по уровню (`INFO` / `ERROR`).
  - `desktop_ocr` / `desktop_ocr_near` — офлайн-OCR Windows (`Windows.Media.Ocr` с тёплым движком): компактный вывод `[idx] text @ x,y`, OCR вокруг якоря, `diff_from_previous=true` и захват перекрытых окон (`capture_occluded=true`).
  - `desktop_find_image`, `desktop_scroll_until` — поиск иконок по шаблону и авто-скролл до появления текста/картинки с опциональным кликом.
  - `desktop_get_pixel`, `desktop_wait_stable`, `wait_content_ready`, `desktop_wait_cursor_idle` — проверка цвета пикселя, стабилизации кадра, непустого рендера (графики/React) и занятости курсора.
  - `desktop_open_url` — мгновенное открытие URL в Chrome без ввода в адресную строку.
- **Видимость чата Antigravity, безопасность и раскладка**:
  - `desktop_arrange_workspace` — размещает окно Antigravity сбоку (`~30%`), а целевое окно — в остальной области (`~70%`), либо разносит их по разным мониторам (`chat_monitor_id`, `target_monitor_id`).
  - `desktop_safety_policy` — защита окна чата (`protect_chat`), запретные области экрана (`protected_regions`) и подтверждение опасных горячих клавиш (`confirm_dangerous`).
  - `desktop_overlay` — HiDPI клик-прозрачный оверлей (скрыт от OCR/скриншотов через `WDA_EXCLUDEFROMCAPTURE`) с немедленным прерыванием операций по физическому нажатию `ESC` (`start` / `stop` / `reset` / `status`).
  - `desktop_set_topmost`, `desktop_restore_layout` — закрепление окна поверх других и восстановление исходной раскладки.
- **Экран и мониторы**:
  - `desktop_get_monitors` — список мониторов, координаты и DPI-масштаб.
  - `desktop_capture_screen` — снимок всего виртуального рабочего стола, отдельного монитора или области (`jpeg` / `webp` / `png`, `grayscale`, маркер курсора, `grid=true`, `return_image=false` при сохранении для субагента).
  - `desktop_capture_window` — снимок конкретного окна по `hwnd` (при `capture_occluded=true` использует `Windows.Graphics.Capture` с fallback на `PrintWindow`).
- **Окна, диалоги, процессы и Windows UI Automation**:
  - `desktop_list_windows`, `desktop_focus_window`, `desktop_window_action`, `desktop_wait_dialog` (модальные и дочерние диалоги процесса), `desktop_handle_file_dialog` (автозаполнение диалогов «Открыть/Сохранить» `#32770`).
  - `desktop_process_control` — список процессов, проверка зависания окна (`IsHungAppWindow`) и завершение процесса.
  - `desktop_get_ui_tree`, `desktop_find_elements`, `desktop_window_state`, `desktop_uia_read` — чтение дерева, значений, чекбоксов, списков и таблиц (`GridPattern`) без кликов.
  - `desktop_uia_invoke` (в т.ч. по `element_index`), `desktop_uia_set_value`, `desktop_uia_scroll` (`ScrollPattern` / `ScrollIntoView`).
- **Мышь, клавиатура и буфер обмена**:
  - `desktop_get_cursor_pos`, `desktop_mouse_move`, `desktop_mouse_click` (`(x, y)`, `hwnd` + `relative=true`, `element_index`, `ocr_index`, `offset_x/y`, `modifiers`), `desktop_mouse_drag`, `desktop_mouse_scroll`.
  - `desktop_type_text` (`paste=true`), `desktop_press_hotkey` (`confirm_dangerous`), `desktop_keyboard_layout` (получение/переключение `en` / `ru` / KLID).
  - `desktop_clipboard_get`, `desktop_clipboard_set`, `desktop_clipboard_extra` (`set_image`, `set_files`, `get_files`), `desktop_wait`.

## Переменные окружения (опционально)

По умолчанию открыт **полный доступ** ко всем окнам. При желании поведение можно настроить в `mcp_config.json` через `env`:
- `DESKTOP_MCP_DRY_RUN=1` — режим симуляции без реальных кликов и ввода текста.
- `DESKTOP_MCP_OVERLAY=1` — автоматический показ экранного оверлея и прослушивание `ESC` при управлении ПК (`0` — выключить автопоказ).
- `DESKTOP_MCP_MACROS_FILE=C:\path\to\macros.json` — путь к файлу сохранённых макросов `desktop_macro` (по умолчанию `~/.desktop_mcp/macros.json`).
- `DESKTOP_MCP_LOG_FILE=C:\path\to\server.log` — переопределение пути лог-файла сервера (по умолчанию включён ротируемый `~/.desktop_mcp/server.log`, задайте `off` для отключения).
- `DESKTOP_MCP_PROTECT_CHAT=1` — запрещать клики/перетаскивания по окну Antigravity.
- `DESKTOP_MCP_PROTECTED_REGION=0,0,900,2000` — запретная область координат (можно несколько через `;`).
- `DESKTOP_MCP_CONFIRM_DANGEROUS=1` — требовать `confirm_dangerous=true` для опасных хоткеев (`Alt+F4`, `Shift+Delete`, `Win+L`).
- `DESKTOP_MCP_LOG_LEVEL=INFO` — уровень логирования в `stderr`.
- `DESKTOP_MCP_LOG_FILE=C:\path\to\desktop_mcp.log` — запись аудит-лога в файл.
- `DESKTOP_MCP_BLOCKED_PROCESSES=keepass.exe,1password.exe` — чёрный список процессов.
- `DESKTOP_MCP_ALLOWED_PROCESSES=notepad.exe,chrome.exe` — белый список процессов.

## Запуск и тесты

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
