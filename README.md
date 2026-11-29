# desktop-mcp

Локальный MCP-сервер для Windows (`stdio`), позволяющий ИИ-агенту считывать экран и управлять компьютером.

## Возможности (42 инструмента)

- **Пакетное выполнение, запуск программ и быстрое чтение экрана**:
  - `desktop_list_apps` / `desktop_launch_app` — поиск и мгновенный запуск установленных/открытых приложений Windows (`App Paths` + Меню «Пуск») без `Win+R`.
  - `desktop_window_state` — компактный снимок состояния окна за 1 вызов (`focused_element`, индексированное дерево UIA `[0] ... @ x,y` и опционально OCR), чтобы ответ не выгружался в файл.
  - `desktop_batch` — выполняет до 50 шагов за **один вызов MCP** с замером `elapsed_ms` на шаг, условным выполнением (`if_text_exists`, `if_text_missing`, `if_window_exists`, `if_window_missing`), `optional: true`, `retries` и поддержкой `capture_region`, `webp`, `grayscale`, `return_image`, `grid=true`.
  - `desktop_ocr` / `desktop_ocr_near` — офлайн-OCR Windows (`Windows.Media.Ocr`): компактный вывод `[idx] text @ x,y`, OCR вокруг якоря `anchor_text` или `(x, y)`, режим `diff_from_previous=true` и захват перекрытых окон (`capture_occluded=true`).
  - `desktop_find_image` — поиск иконок и визуальных шаблонов по экрану/окну (NumPy coarse-to-fine) с поддержкой ожидания появления.
  - `desktop_get_pixel`, `desktop_wait_stable`, `desktop_wait_cursor_idle` — проверка цвета пикселя, стабилизации кадра и занятости курсора ожидания.
  - `desktop_open_url` — мгновенное открытие URL в Chrome без ввода в адресную строку.
- **Видимость чата Antigravity, безопасность и раскладка**:
  - `desktop_arrange_workspace` — размещает окно Antigravity сбоку (`~30%`), а целевое окно — в остальной рабочей области (`~70%`), чтобы чат всегда оставался на виду и не мешал кликам.
  - `desktop_safety_policy` — защита окна чата (`protect_chat`), запретные области экрана (`protected_regions`) и подтверждение опасных горячих клавиш (`confirm_dangerous`).
  - `desktop_overlay` — полупрозрачный клик-прозрачный оверлей (скрыт от OCR/скриншотов через `WDA_EXCLUDEFROMCAPTURE`) с немедленным прерыванием операций по физическому нажатию `ESC` (`start` / `stop` / `reset` / `status`).
  - `desktop_set_topmost`, `desktop_restore_layout` — закрепление окна поверх других и восстановление исходной раскладки.
- **Экран и мониторы**:
  - `desktop_get_monitors` — список мониторов, координаты и DPI-масштаб.
  - `desktop_capture_screen` — снимок всего виртуального рабочего стола, отдельного монитора или области (`jpeg` / `webp` / `png`, `grayscale`, маркер курсора, `grid=true`, `return_image=false` при сохранении для субагента).
  - `desktop_capture_window` — снимок конкретного окна по `hwnd` (при `capture_occluded=true` использует `Windows.Graphics.Capture` с fallback на `PrintWindow`).
- **Окна, диалоги, процессы и Windows UI Automation**:
  - `desktop_list_windows`, `desktop_focus_window`, `desktop_window_action`, `desktop_wait_dialog` (модальные и дочерние диалоги процесса).
  - `desktop_process_control` — список процессов, проверка зависания окна (`IsHungAppWindow`) и завершение процесса.
  - `desktop_get_ui_tree`, `desktop_find_elements`, `desktop_window_state`, `desktop_uia_read` — чтение дерева, значений, чекбоксов, списков и таблиц (`GridPattern`) без кликов.
  - `desktop_uia_invoke` (в т.ч. по `element_index`), `desktop_uia_set_value`, `desktop_uia_scroll` (`ScrollPattern` / `ScrollIntoView`).
- **Мышь, клавиатура и буфер обмена**:
  - `desktop_get_cursor_pos`, `desktop_mouse_move`, `desktop_mouse_click` (`(x, y)`, `hwnd` + `relative=true`, `element_index`, `ocr_index`, `modifiers`), `desktop_mouse_drag`, `desktop_mouse_scroll`.
  - `desktop_type_text` (`paste=true`), `desktop_press_hotkey` (`confirm_dangerous`), `desktop_keyboard_layout` (получение/переключение `en` / `ru` / KLID).
  - `desktop_clipboard_get`, `desktop_clipboard_set`, `desktop_clipboard_extra` (`set_image`, `set_files`, `get_files`), `desktop_wait`.

## Переменные окружения (опционально)

По умолчанию открыт **полный доступ** ко всем окнам. При желании поведение можно настроить в `mcp_config.json` через `env`:
- `DESKTOP_MCP_DRY_RUN=1` — режим симуляции без реальных кликов и ввода текста.
- `DESKTOP_MCP_OVERLAY=1` — автоматический показ экранного оверлея и прослушивание `ESC` при управлении ПК (`0` — выключить автопоказ).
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
