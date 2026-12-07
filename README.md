# desktop-mcp

Локальный MCP-сервер для Windows (`stdio`), позволяющий ИИ-агенту считывать экран и управлять компьютером.

## Инструменты (17)

| Инструмент | Что делает |
|---|---|
| `desktop_app` | `ensure` (найти или открыть окно, разложить, вернуть `hwnd` и элементы), `launch`, `open_url`, `list` |
| `desktop_window` | `list`, `focus`, `minimize`, `maximize`, `restore`, `close`, `arrange`, `set_topmost`, `restore_layout` |
| `desktop_ui` | чтение UI Automation: `state`, `tree`, `find`, `read` |
| `desktop_ui_action` | `invoke`, `set_value`, `scroll` без наведения мыши |
| `desktop_ocr` | офлайн-OCR (русский и английский вместе), в том числе вокруг якоря или точки |
| `desktop_screenshot` | снимок окна, монитора или области |
| `desktop_find_image` | поиск значка по шаблону |
| `desktop_mouse` | `click`, `move`, `drag`, `scroll`, `down`, `up`, `position` |
| `desktop_keyboard` | `type`, `hotkey`, `get_layout`, `set_layout` |
| `desktop_clipboard` | `get`, `set`, `get_files`, `set_files`, `set_image` |
| `desktop_wait` | `time`, `stable`, `content`, `text`, `text_gone`, `window`, `window_closed`, `image`, `pixel`, `cursor_idle`, `dialog` |
| `desktop_scroll_until` | прокрутка до текста или картинки |
| `desktop_file_dialog` | заполнение диалога «Открыть/Сохранить» |
| `desktop_process` | `list`, `is_hung`, `kill` |
| `desktop_batch` | до 50 шагов за один вызов |
| `desktop_macro` | сохранённые пакеты с `${param}` (`$${param}` — буквально) |
| `desktop_control` | `status`, `start`, `stop`, `update`, `abort`, `reset`, `policy`, `monitors`, `logs` |

## Правила `desktop_batch`

- Переменные: `$last_hwnd`, `$last_dialog`, `$last_x`, `$last_y` и имена из `save_as`. Прочий текст с `$` (например `$HOME`) остаётся как есть, `$$name` — всегда буквально.
- Неудачный шаг ожидания или поиска **останавливает пакет**, если у него нет `optional: true`. Исключение: `wait_stable`, когда экран вообще не менялся.
- При ошибке к ответу прикладывается снимок экрана (`capture_on_error=false` отключает).
- У `window_action` операция задаётся ключом `operation`.
- Неизвестные ключи шага перечисляются в `ignored_keys`.

## Безопасность

- **ESC** на физической клавиатуре останавливает автоматизацию во время действий и ещё 60 секунд после последнего. Продолжить может только пользователь: **Ctrl+Alt+R**. Агент снимает лишь ту блокировку, которую поставил сам.
- Настройки из переменных окружения агент может только ужесточить.
- С `DESKTOP_MCP_CONFIRM_DANGEROUS=1` опасные сочетания (`Alt+F4`, `Shift+Delete`, `Ctrl+Alt+Delete`, `Win+L`) требуют вашего «Да» в системном окне.
- `protect_chat` запрещает клики, ввод с клавиатуры и действия UIA в окне Antigravity.
- Списки процессов проверяются по окну под курсором; запрещённые окна на снимках экрана закрашиваются.

## Переменные окружения (задаются в `env` файла `mcp_config.json`)

| Переменная | Значение |
|---|---|
| `DESKTOP_MCP_PROTECT_CHAT=1` | защищать окно Antigravity |
| `DESKTOP_MCP_PROTECTED_REGION=0,0,900,2000` | запретные области (несколько через `;`) |
| `DESKTOP_MCP_CONFIRM_DANGEROUS=1` | подтверждать опасные сочетания клавиш |
| `DESKTOP_MCP_BLOCKED_PROCESSES=keepass.exe` | чёрный список процессов |
| `DESKTOP_MCP_ALLOWED_PROCESSES=notepad.exe,chrome.exe` | белый список процессов |
| `DESKTOP_MCP_DRY_RUN=1` | симуляция без кликов и ввода |
| `DESKTOP_MCP_OVERLAY=0` | не показывать рамку (ESC при этом работает) |
| `DESKTOP_MCP_ESC_ARM_SECONDS=60` | сколько секунд ESC действует после последнего действия |
| `DESKTOP_MCP_ALLOW_AGENT_RESET=1` | разрешить агенту снимать блокировку ESC |
| `DESKTOP_MCP_MACROS_FILE` | файл макросов (по умолчанию `~/.desktop_mcp/macros.json`) |
| `DESKTOP_MCP_LOG_FILE` | файл лога (по умолчанию `~/.desktop_mcp/server.log`, `off` отключает) |
| `DESKTOP_MCP_LOG_LEVEL=INFO` | уровень лога |

## Переход с версии 0.1 (47 инструментов)

Имена шагов `desktop_batch` не менялись, сохранённые макросы работают.

| Было | Стало |
|---|---|
| `desktop_ensure_window`, `desktop_launch_app`, `desktop_open_url`, `desktop_list_apps` | `desktop_app` |
| `desktop_list_windows`, `desktop_focus_window`, `desktop_window_action`, `desktop_arrange_workspace`, `desktop_set_topmost`, `desktop_restore_layout` | `desktop_window` |
| `desktop_window_state`, `desktop_get_ui_tree`, `desktop_find_elements`, `desktop_uia_read` | `desktop_ui` |
| `desktop_uia_invoke`, `desktop_uia_set_value`, `desktop_uia_scroll` | `desktop_ui_action` |
| `desktop_ocr_near` | `desktop_ocr` (с `anchor_text` или `x`, `y`) |
| `desktop_capture_screen`, `desktop_capture_window` | `desktop_screenshot` |
| `desktop_mouse_move`, `desktop_mouse_click`, `desktop_mouse_drag`, `desktop_mouse_scroll`, `desktop_get_cursor_pos` | `desktop_mouse` |
| `desktop_type_text`, `desktop_press_hotkey`, `desktop_keyboard_layout` | `desktop_keyboard` |
| `desktop_clipboard_get`, `desktop_clipboard_set`, `desktop_clipboard_extra` | `desktop_clipboard` |
| `desktop_wait_stable`, `desktop_wait_cursor_idle`, `desktop_wait_dialog`, `desktop_get_pixel` | `desktop_wait` |
| `desktop_handle_file_dialog` | `desktop_file_dialog` |
| `desktop_process_control` | `desktop_process` |
| `desktop_overlay`, `desktop_safety_policy`, `desktop_get_logs`, `desktop_get_monitors` | `desktop_control` |

## Установка и тесты

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
```

```powershell
.\.venv\Scripts\python.exe -m pip install -e .[dev]
```

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

```powershell
.\.venv\Scripts\ruff.exe check src tests
```
