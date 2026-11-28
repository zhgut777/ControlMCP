# desktop-mcp

Локальный MCP-сервер для Windows (`stdio`), позволяющий ИИ-агенту считывать экран и управлять компьютером.

## Возможности (30 инструментов)

- **Пакетное выполнение, запуск программ и быстрое чтение экрана**:
  - `desktop_list_apps` / `desktop_launch_app` — поиск и мгновенный запуск установленных/открытых приложений Windows (`App Paths` + Меню «Пуск») без `Win+R`.
  - `desktop_window_state` — компактный снимок состояния окна за 1 вызов (`focused_element`, индексированное дерево UIA `[0] ... @ x,y` и опционально OCR), чтобы ответ не выгружался в файл.
  - `desktop_batch` — выполняет последовательность шагов (`launch_app`, `arrange_workspace`, `focus_window`, `window_state`, `open_url`, `click`, `click_text`, `move`, `drag`, `scroll`, `type` + `paste`, `hotkey`, `uia_invoke`, `uia_set_value`, `uia_set_by_index`, `ocr`, `wait`, `wait_stable`, `wait_window`, `wait_text`) за **один вызов MCP**, с поддержкой `capture_region`, `webp`, `grayscale`, `return_image` и координатной сеткой `grid=true`.
  - `desktop_ocr` — встроенный офлайн-OCR Windows (`Windows.Media.Ocr`) за ~30–150 мс: по умолчанию возвращает компактный список `[idx] text @ x,y` и поддерживает `capture_occluded=true` для перекрытых окон.
  - `desktop_wait_stable` — ждёт изменения и стабилизации экрана по пиксельному diff (вместо слепых пауз).
  - `desktop_open_url` — мгновенное открытие URL в Chrome без ввода в адресную строку.
- **Видимость чата Antigravity и раскладка рабочего стола**:
  - `desktop_arrange_workspace` — размещает окно Antigravity сбоку (`~30%`), а целевое окно — в остальной рабочей области (`~70%`), чтобы чат всегда оставался на виду и не мешал кликам.
  - `desktop_set_topmost`, `desktop_restore_layout` — закрепление окна поверх других и восстановление исходной раскладки.
- **Экран и мониторы**:
  - `desktop_get_monitors` — список мониторов, координаты и DPI-масштаб.
  - `desktop_capture_screen` — снимок всего виртуального рабочего стола, отдельного монитора или области (`jpeg` / `webp` / `png`, `grayscale`, маркер курсора, `grid=true`, `return_image=false` при сохранении для субагента).
  - `desktop_capture_window` — снимок конкретного окна по `hwnd` (включая `capture_occluded=true` через `PrintWindow`).
- **Окна и Windows UI Automation**:
  - `desktop_list_windows`, `desktop_focus_window`, `desktop_window_action` (`minimize`, `maximize`, `restore`, `close`).
  - `desktop_get_ui_tree`, `desktop_find_elements`, `desktop_window_state` — структура и координаты UI-элементов без OCR.
  - `desktop_uia_invoke`, `desktop_uia_set_value` — нажатие кнопок и ввод значений через UI Automation.
- **Мышь, клавиатура и буфер обмена**:
  - `desktop_get_cursor_pos`, `desktop_mouse_move`, `desktop_mouse_click` (экранные `(x, y)`, относительные `hwnd` + `relative=true`, либо кэшированные `element_index` / `ocr_index`), `desktop_mouse_drag`, `desktop_mouse_scroll`.
  - `desktop_type_text` (Unicode или мгновенная вставка через буфер обмена `paste=true`), `desktop_press_hotkey`.
  - `desktop_clipboard_get`, `desktop_clipboard_set`, `desktop_wait`.

## Переменные окружения (опционально)

По умолчанию открыт **полный доступ** ко всем окнам. При желании поведение можно настроить в `mcp_config.json` через `env`:
- `DESKTOP_MCP_DRY_RUN=1` — режим симуляции без реальных кликов и ввода текста.
- `DESKTOP_MCP_LOG_LEVEL=INFO` — уровень логирования в `stderr`.
- `DESKTOP_MCP_LOG_FILE=C:\path\to\desktop_mcp.log` — запись аудит-лога в файл.
- `DESKTOP_MCP_BLOCKED_PROCESSES=keepass.exe,1password.exe` — чёрный список процессов.
- `DESKTOP_MCP_ALLOWED_PROCESSES=notepad.exe,chrome.exe` — белый список процессов.

## Запуск и тесты

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
