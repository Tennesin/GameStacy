"""Локальный редактор сценариев опросов (Tkinter). Только для разработчика, на сервере не нужен.

Запуск: правый клик по файлу в PyCharm -> Run 'poll_editor'
или из корня проекта:  python dev_tools/poll_editor.py [путь_к_сценарию.json]

Использует ту же модель и проверку, что и сама игра (games/poll/models.py), поэтому результат
совместим с командой -pollscript import. Горячие клавиши с буквами рассчитаны на Windows
(работают в любой раскладке)."""
import base64
import io
import re
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageOps, ImageTk

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from games.poll.models import PollFormatError, PollScript, decode_background, parse_participants
from games.poll.rules import (
    POLL_BG_DIM, POLL_BG_H, POLL_BG_MAX_BYTES, POLL_BG_QUALITY, POLL_BG_W, POLL_DEFAULT_EMOJI,
    POLL_SCRIPT_NAME_MAX, POLL_TEXT_MAX, POLL_TITLE_MAX,
)

RESAMPLE = getattr(Image, "Resampling", Image).LANCZOS

POLLS_DIR = ROOT / "polls_export"                       # папка по умолчанию в окнах «Открыть/Сохранить»
SERVER_DIR = "/home/ubuntu/stacy/polls_import"          # куда файл кладётся на сервере

HELP_TEXT = """ПОЛЯ
  Имя сценария - короткое слово для консоли: -poll ИМЯ ID_канала срок.
    Буквы, цифры, «_» и «-», без пробелов. Слова list и stop заняты.
  Название опроса - попадёт на итоговую картинку. Не длиннее %(title)d символов.
  Текст опроса - то, что увидят в сообщении с кнопкой «Голосовать». Не длиннее %(text)d символов.
  Значок заголовка - эмодзи перед названием в сообщении опроса. Пусто - %(emoji)s.
    Обычный эмодзи вставляется самим символом (в Windows: Win + точка).
    Эмодзи сервера - кодом <:имя:ID>. Чтобы узнать код, отправьте в Discord \\:имя:
  Анонимный опрос - после голосования не сохраняется, кто за кого проголосовал; в итогах только
    число голосов победителя и его процент. Если галочки нет, в итогах будет список «кто за кого».
  Участники (кандидаты) - ID пользователей и ролей через пробел, запятую или с новой строки.
    Роль пишется так: role:123456789012345678 (также допустимо r: и роль:).
    Роли раскрываются в людей в момент запуска опроса на сервере; боты не берутся.
  Голосовать может любой участник сервера, но выбрать самого себя нельзя.
  Фон итоговой картинки - необязательная своя картинка вместо стандартного тёмного фона.
    Подходят PNG, JPG, WEBP, BMP. Лучше всего 1800 x 1440 (пропорции 5:4), не меньше 900 x 720.
    Редактор сам обрежет по центру и сожмёт. Поверх накладывается затемнение, чтобы читался текст.

КНОПКИ
  Проверить - показывает все ошибки сразу.
  Сохранить - рабочий файл, чтобы продолжить править позже. Список участников должен быть записан верно.
  Экспорт для сервера - проверяет сценарий и пишет файл polls_ИМЯ.json для команды -pollscript import.

ГОРЯЧИЕ КЛАВИШИ
  Ctrl+N новый, Ctrl+O открыть, Ctrl+S сохранить, Ctrl+Shift+S сохранить как, Ctrl+E проверить""" % {
    "title": POLL_TITLE_MAX, "text": POLL_TEXT_MAX, "emoji": POLL_DEFAULT_EMOJI}

def safe_name(name: str) -> str:
    """Имя для файла: только латиница, цифры, «_» и «-». Настоящее имя сценария лежит внутри файла."""
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "poll"

def prepare_background(im: "Image.Image") -> bytes:
    """Картинка -> JPEG нужного размера (обрезка по центру до 5:4), не тяжелее POLL_BG_MAX_BYTES."""
    im = ImageOps.exif_transpose(im).convert("RGB")
    im = ImageOps.fit(im, (POLL_BG_W, POLL_BG_H), RESAMPLE)
    for quality in (POLL_BG_QUALITY, 70, 60, 50):
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True)
        if buf.tell() <= POLL_BG_MAX_BYTES:
            return buf.getvalue()
    raise ValueError("Не удалось сжать картинку до допустимого размера: возьмите менее детальную.")

class PollEditor:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.path = None                                # файл, в который сохраняем
        self.dirty = False
        self._loading = False                           # идёт заполнение полей из сценария: изменений нет
        self.bg_b64 = ""                                # фон сценария (JPEG в base64); пусто - стандартный
        self.bg_photo = None                            # ссылка на превью (иначе картинку удалит сборщик мусора)
        self.bg_var = tk.StringVar()

        self.script_var = tk.StringVar()
        self.title_var = tk.StringVar()
        self.emoji_var = tk.StringVar()
        self.anon_var = tk.BooleanVar(value=True)
        self.title_count = tk.StringVar()
        self.text_count = tk.StringVar()
        self.people_count = tk.StringVar()
        self.msg_var = tk.StringVar(value="Заполните поля и нажмите «Проверить».")

        self._build_ui()
        self.load_script(PollScript(), None)

    # ==================== Интерфейс ====================

    def _caption(self, parent, row: int, text: str, counter: tk.StringVar = None):
        bar = ttk.Frame(parent)
        bar.grid(row=row, column=0, sticky="we", pady=(8, 2))
        ttk.Label(bar, text=text).pack(side="left")
        if counter is not None:
            ttk.Label(bar, textvariable=counter, foreground="#6b7380").pack(side="right")

    def _entry(self, parent, row: int, var: tk.StringVar) -> ttk.Entry:
        entry = ttk.Entry(parent, textvariable=var)
        entry.grid(row=row, column=0, sticky="we")
        entry.bind("<Control-KeyPress>", self.on_ctrl)
        return entry

    def _text(self, parent, row: int, height: int) -> tk.Text:
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        box = tk.Text(frame, height=height, wrap="word", undo=True, font=("Segoe UI", 10))
        bar = ttk.Scrollbar(frame, command=box.yview)
        box.config(yscrollcommand=bar.set)
        box.grid(row=0, column=0, sticky="nsew")
        bar.grid(row=0, column=1, sticky="ns")
        box.bind("<<Modified>>", self.on_text_modified)
        box.bind("<Control-KeyPress>", self.on_ctrl)
        return box

    def _build_ui(self):
        root = self.root
        root.minsize(760, 660)

        menu = tk.Menu(root)
        file_m = tk.Menu(menu, tearoff=0)
        file_m.add_command(label="Новый сценарий", accelerator="Ctrl+N", command=self.new_script)
        file_m.add_command(label="Открыть…", accelerator="Ctrl+O", command=self.open_file)
        file_m.add_command(label="Сохранить", accelerator="Ctrl+S", command=self.save)
        file_m.add_command(label="Сохранить как…", accelerator="Ctrl+Shift+S",
                           command=lambda: self.save(as_new=True))
        file_m.add_separator()
        file_m.add_command(label="Экспорт для сервера…", command=self.export)
        file_m.add_separator()
        file_m.add_command(label="Выход", command=self.on_close)
        menu.add_cascade(label="Файл", menu=file_m)
        edit_m = tk.Menu(menu, tearoff=0)
        edit_m.add_command(label="Проверить сценарий", accelerator="Ctrl+E", command=self.check)
        menu.add_cascade(label="Правка", menu=edit_m)
        menu.add_command(label="Справка", command=lambda: messagebox.showinfo("Справка", HELP_TEXT))
        root.config(menu=menu)

        ttk.Label(root, textvariable=self.msg_var, anchor="w").pack(fill="x", side="bottom", padx=6, pady=2)
        main = ttk.Frame(root, padding=10)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(5, weight=2)
        main.rowconfigure(8, weight=2)
        main.rowconfigure(11, weight=1)

        self._caption(main, 0, f"Имя сценария (его вводят в консоли; до {POLL_SCRIPT_NAME_MAX} символов, без пробелов)")
        self.script_entry = self._entry(main, 1, self.script_var)
        self._caption(main, 2, "Название опроса (будет на итоговой картинке)", self.title_count)
        self.title_entry = self._entry(main, 3, self.title_var)
        self._caption(main, 4, "Текст опроса (его увидят в сообщении)", self.text_count)
        self.body = self._text(main, 5, 7)
        opts = ttk.Frame(main)
        opts.grid(row=6, column=0, sticky="we", pady=(8, 0))
        emoji_row = ttk.Frame(opts)
        emoji_row.pack(fill="x", pady=(0, 6))
        ttk.Label(emoji_row, text="Значок заголовка:").pack(side="left")
        emoji_entry = ttk.Entry(emoji_row, textvariable=self.emoji_var, width=36)
        emoji_entry.pack(side="left", padx=6)
        emoji_entry.bind("<Control-KeyPress>", self.on_ctrl)
        ttk.Label(emoji_row, text=f"пусто - {POLL_DEFAULT_EMOJI}", foreground="#6b7380").pack(side="left")
        ttk.Checkbutton(opts, text="Анонимный опрос: после голосования не сохраняется, кто за кого проголосовал",
                        variable=self.anon_var).pack(anchor="w")
        bg_row = ttk.Frame(opts)
        bg_row.pack(fill="x", pady=(6, 0))
        ttk.Label(bg_row, text="Фон итоговой картинки:").pack(side="left")
        ttk.Button(bg_row, text="Выбрать…", command=self.pick_background).pack(side="left", padx=6)
        ttk.Button(bg_row, text="Убрать", command=self.clear_background).pack(side="left")
        ttk.Label(bg_row, textvariable=self.bg_var, foreground="#6b7380").pack(side="left", padx=10)
        self.bg_thumb = ttk.Label(bg_row)
        self.bg_thumb.pack(side="right")
        self._caption(main, 7, "Участники: ID пользователей и ролей через пробел или запятую; роль - role:ID",
                      self.people_count)
        self.people = self._text(main, 8, 7)

        row = ttk.Frame(main)
        row.grid(row=9, column=0, sticky="we", pady=(10, 0))
        ttk.Button(row, text="Проверить (Ctrl+E)", command=self.check).pack(side="left")
        ttk.Button(row, text="Сохранить (Ctrl+S)", command=self.save).pack(side="left", padx=6)
        ttk.Button(row, text="Экспорт для сервера…", command=self.export).pack(side="left")

        self._caption(main, 10, "Результат проверки")
        rep = ttk.Frame(main)
        rep.grid(row=11, column=0, sticky="nsew")
        rep.columnconfigure(0, weight=1)
        rep.rowconfigure(0, weight=1)
        self.report = tk.Text(rep, height=9, wrap="word", state="disabled", font=("Segoe UI", 9))
        sb = ttk.Scrollbar(rep, command=self.report.yview)
        self.report.config(yscrollcommand=sb.set)
        self.report.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")

        for var in (self.script_var, self.title_var, self.emoji_var, self.anon_var):
            var.trace_add("write", self.on_change)
        root.bind("<Control-KeyPress>", self.on_ctrl)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    def msg(self, text: str):
        self.msg_var.set(text)

    def show_report(self, text: str):
        self.report.config(state="normal")
        self.report.delete("1.0", "end")
        self.report.insert("1.0", text)
        self.report.config(state="disabled")

    # ==================== Состояние ====================

    def on_change(self, *_):
        if self._loading:
            return
        self.dirty = True
        self.update_counters()
        self.update_title()

    def on_text_modified(self, event):
        box = event.widget
        if not box.edit_modified():                     # сброс флага мы делаем сами: он вызывает это событие ещё раз
            return
        box.edit_modified(False)
        self.on_change()

    def on_ctrl(self, e):
        """Горячие клавиши по кодам Windows: работают в любой раскладке и внутри полей ввода."""
        k, shift = e.keycode, bool(e.state & 0x1)
        if k == 83:
            self.save(as_new=shift)
        elif k == 79:
            self.open_file()
        elif k == 78:
            self.new_script()
        elif k == 69:
            self.check()
        else:
            return None                                 # Ctrl+C, Ctrl+V и прочее остаётся стандартным
        return "break"                                  # чужая обработка (например, Ctrl+O в Text) не нужна

    def update_counters(self):
        self.title_count.set(f"{len(self.title_var.get().strip())} / {POLL_TITLE_MAX}")
        self.text_count.set(f"{len(self.body.get('1.0', 'end').strip())} / {POLL_TEXT_MAX}")
        users, roles, err = parse_participants(self.people.get("1.0", "end"))
        self.people_count.set(f"ошибка в списке: {err}" if err else
                              f"пользователей: {len(users)} · ролей: {len(roles)}")

    def update_title(self):
        mark = " *" if self.dirty else ""
        file = f" [{self.path.name}]" if self.path else ""
        name = self.script_var.get().strip() or "без имени"
        self.root.title(f"Редактор опросов Стейси — {name}{file}{mark}")

    def read_form(self) -> tuple:
        """(сценарий из полей, текст ошибки в списке участников или None)."""
        users, roles, err = parse_participants(self.people.get("1.0", "end"))
        script = PollScript(script=self.script_var.get().strip(), title=self.title_var.get().strip(),
                            text=self.body.get("1.0", "end").strip(), anonymous=bool(self.anon_var.get()),
                            users=users, roles=roles, background=self.bg_b64,
                            emoji=self.emoji_var.get().strip())
        return script, err

    @staticmethod
    def _set_text(box: tk.Text, value: str):
        box.delete("1.0", "end")
        box.insert("1.0", value)
        box.edit_modified(False)                        # событие <<Modified>> от этой вставки придёт позже и уже ничего не отметит
        box.edit_reset()                                # Ctrl+Z не должен стирать только что открытый сценарий

    def load_script(self, s: PollScript, path):
        self._loading = True
        self.script_var.set(s.script)
        self.title_var.set(s.title)
        self.emoji_var.set(s.emoji)
        self.anon_var.set(s.anonymous)
        self._set_text(self.body, s.text)
        self._set_text(self.people, s.participants_text())
        self.set_background(s.background, mark=False)
        self._loading = False
        self.path = Path(path) if path else None
        self.dirty = False
        self.show_report("")
        self.update_counters()
        self.update_title()

    # ==================== Фон итоговой картинки ====================

    def set_background(self, b64: str, mark: bool = True):
        """Запоминает фон и обновляет подпись и превью. mark: считать сценарий изменённым."""
        self.bg_b64 = b64
        self.bg_photo = None
        raw = decode_background(b64)
        if not raw:
            self.bg_var.set("нет (стандартный тёмный фон)")
            self.bg_thumb.config(image="")
        else:
            text = f"загружен, {len(raw) // 1024} КБ"
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    prev = im.convert("RGB")
                prev.thumbnail((144, 115), RESAMPLE)
                prev = Image.blend(prev, Image.new("RGB", prev.size, (0, 0, 0)), POLL_BG_DIM)
                self.bg_photo = ImageTk.PhotoImage(prev)
                self.bg_thumb.config(image=self.bg_photo)
            except Exception:
                text = "файл фона не читается"
                self.bg_thumb.config(image="")
            self.bg_var.set(text)
        if mark:
            self.dirty = True
            self.update_title()

    def pick_background(self):
        path = filedialog.askopenfilename(
            title="Фон итоговой картинки",
            filetypes=[("Изображения", "*.png *.jpg *.jpeg *.webp *.bmp"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            with Image.open(path) as im:
                im.load()
                size = im.size
                data = prepare_background(im)
        except (OSError, ValueError) as e:              # не картинка, повреждена или не сжалась
            messagebox.showerror("Фон", f"Не удалось загрузить картинку:\n{e}")
            return
        self.set_background(base64.b64encode(data).decode("ascii"))
        notes = []
        if size[0] < POLL_BG_W // 2 or size[1] < POLL_BG_H // 2:
            notes.append(f"исходник {size[0]}x{size[1]} меньше {POLL_BG_W // 2}x{POLL_BG_H // 2}: "
                         "фон будет размытым")
        if abs(size[0] / size[1] - POLL_BG_W / POLL_BG_H) > 0.05:
            notes.append("пропорции не 5:4: края обрезаны по центру")
        self.msg("Фон загружен" + (" (" + "; ".join(notes) + ")" if notes else "") + ".")

    def clear_background(self):
        self.set_background("")
        self.msg("Фон убран: будет стандартный.")

    # ==================== Проверка ====================

    def check(self) -> bool:
        s, err = self.read_form()
        errors = s.validate_fields() + ([err] if err else s.validate_participants())
        if errors:
            lines = [f"❌ Ошибок: {len(errors)}. Экспорт невозможен.", "", "Ошибки:"] + [f"• {e}" for e in errors]
        else:
            lines = ["✅ Сценарий проверен: ошибок нет."]
        if err is None:
            lines += ["", f"Имя для консоли: {s.script or '—'}",
                      f"Значок заголовка: {s.emoji or POLL_DEFAULT_EMOJI}",
                      f"Анонимный: {'да' if s.anonymous else 'нет (в итогах будет список «кто за кого»)'}",
                      f"Фон: {'свой' if s.background else 'стандартный'}",
                      f"Участников-людей: {len(s.users)}, ролей: {len(s.roles)}"]
            warns = []
            if s.roles:
                warns.append("Роли раскрываются в людей при запуске опроса: кандидатами станут те, кто состоит "
                             "в них на тот момент (боты не берутся).")
            if len(s.users) == 1 and not s.roles:
                warns.append("Кандидат всего один: выбирать будет не из чего.")
            if warns:
                lines += ["", "Предупреждения:"] + [f"• {w}" for w in warns]
            if not errors:
                lines += ["", f"После импорта запуск: -poll {s.script} ID_канала 1d"]
        self.show_report("\n".join(lines))
        self.msg("Проверка пройдена." if not errors else f"Ошибок: {len(errors)}.")
        return not errors

    # ==================== Файлы ====================

    def confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel("Несохранённые изменения", "Сохранить изменения в сценарии?")
        if ans is None:
            return False
        return self.save() if ans else True

    def new_script(self):
        if not self.confirm_discard():
            return
        self.load_script(PollScript(), None)
        self.msg("Новый сценарий.")

    def open_file(self, path=None):
        if not self.confirm_discard():
            return
        if path is None:
            POLLS_DIR.mkdir(exist_ok=True)
            path = filedialog.askopenfilename(title="Открыть сценарий", initialdir=str(POLLS_DIR),
                                              filetypes=[("Сценарий JSON", "*.json"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            s = PollScript.from_json(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:            # ValueError: и PollFormatError, и UnicodeDecodeError
            messagebox.showerror("Открыть сценарий", f"Не удалось прочитать сценарий:\n{err}")
            return
        self.load_script(s, path)
        self.msg(f"Открыт сценарий «{s.script or Path(path).stem}».")

    def save(self, as_new: bool = False) -> bool:
        """Сохраняет рабочий файл (ошибки в полях допустимы, но список участников должен читаться)."""
        s, err = self.read_form()
        if err:
            messagebox.showerror("Сохранение", f"Исправьте список участников, иначе он потеряется:\n{err}")
            return False
        path = self.path
        if as_new or path is None:
            POLLS_DIR.mkdir(exist_ok=True)
            chosen = filedialog.asksaveasfilename(
                title="Сохранить сценарий", initialdir=str(POLLS_DIR), initialfile=f"{safe_name(s.script)}.json",
                defaultextension=".json", filetypes=[("Сценарий JSON", "*.json")])
            if not chosen:
                return False
            path = Path(chosen)
        try:
            path.write_text(s.to_json(), encoding="utf-8")
        except OSError as e:
            messagebox.showerror("Сохранение", f"Не удалось сохранить файл:\n{e}")
            return False
        self.path = path
        self.dirty = False
        self.update_title()
        self.msg(f"Сохранено: {path}")
        return True

    def export(self):
        if not self.check():
            messagebox.showerror("Экспорт", "В сценарии есть ошибки (список внизу окна). Экспорт невозможен.")
            return
        s, _err = self.read_form()
        POLLS_DIR.mkdir(exist_ok=True)
        path = filedialog.asksaveasfilename(
            title="Экспорт для сервера", initialdir=str(POLLS_DIR), initialfile=f"polls_{safe_name(s.script)}.json",
            defaultextension=".json", filetypes=[("Сценарий JSON", "*.json")])
        if not path:
            return
        try:
            Path(path).write_text(s.to_json(), encoding="utf-8")
        except OSError as e:
            messagebox.showerror("Экспорт", f"Не удалось сохранить файл:\n{e}")
            return
        name = Path(path).name
        self.msg(f"Экспортировано: {path}")
        messagebox.showinfo(
            "Экспорт готов",
            f"Файл сохранён:\n{path}\n\nНа сервер (PowerShell на ПК):\n"
            f"  scp \"{path}\" stacy:~/stacy/polls_import/\n\n"
            f"В консоли бота:\n  -pollscript import {SERVER_DIR}/{name}\n\n"
            "Если папки polls_import на сервере ещё нет, один раз выполните:\n"
            "  ssh stacy \"mkdir -p ~/stacy/polls_import\"")

    def on_close(self):
        if self.confirm_discard():
            self.root.destroy()

def main():
    root = tk.Tk()
    root.geometry("860x780")
    editor = PollEditor(root)
    if len(sys.argv) > 1:
        root.after(100, lambda: editor.open_file(sys.argv[1]))
    root.mainloop()

if __name__ == "__main__":
    main()