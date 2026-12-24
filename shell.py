"""Read a shell command well enough to see which programs it runs, in which folder and on what.

It is not a shell and runs nothing. It follows quotes, comments, heredocs, subshells, `cd`, plain variables, simple
`for` loops, command substitution, `bash -c`, `eval`, `xargs` and wrappers such as `sudo` and `timeout`.
Text that only the real shell could know becomes UNKNOWN.
"""
import itertools
import os
import re
import tempfile

UNKNOWN = "\ufffc"
LONGEST = 20_000
HERE = "\ue002"                                 # the current folder, from $PWD or $(pwd)
HIDE = {"$": "\ue000", "`": "\ue001"}           # these characters inside single quotes are only text
SHOW = {v: k for k, v in HIDE.items()}
SHELLS = {"bash", "sh", "zsh", "dash", "fish", "ksh"}
KEYWORDS = {"then", "do", "else", "elif", "if", "while", "until", "!", "{", "}", "fi", "done", "esac", "time"}
# Programs that run another program, with their options that take a value in the next word.
WRAPPERS = {"sudo": "-u -g -h -p -C -r -t -U -D -T", "doas": "-u -C", "env": "-u -C -S", "nohup": "", "setsid": "", "command": "",
            "exec": "-a", "builtin": "", "nice": "-n", "ionice": "-c -n -p", "stdbuf": "-i -o -e", "timeout": "-s -k",
            "xargs": "-I -n -P -L -d -a -s -E --max-args --max-procs --delimiter --arg-file"}
OPERATOR = re.compile(r"&&|\|\||;;&?|;&|\|&|[;|()\n]|&(?!>)")
REDIRECT = re.compile(r"<<<|&>>?|>>|>&|>\||<&|<>|[<>](?!\()")
HEREDOC = re.compile(r"<<(?!<)-?[ \t]*")
PLAIN = re.compile(r"[^\s\\'\"$`;&|()<>]+")
SINGLE = re.compile(r"'([^']*)'")
ESCAPED = re.compile(r"\$'((?:\\.|[^'\\])*)'", re.S)
QUOTED = re.compile(r"[^\"\\$`]+")
SKIP = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|[()]""", re.S)
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|([A-Za-z_]\w*))")
ASSIGN = re.compile(r"^([A-Za-z_]\w*)\+?=(.*)$", re.S)


def closing(text, start):
    """The position of the parenthesis that closes one opened just before start."""
    depth = 1
    for match in SKIP.finditer(text, start):
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if not depth:
            return match.start()
    raise ValueError("no closing parenthesis")


def arithmetic(text, at):
    """The end of ((...)) starting here, or None. Its << is a shift, not a heredoc."""
    try:
        inner, outer = closing(text, at + 2), closing(text, at + 1)
    except ValueError:
        return None
    return outer + 1 if text.startswith("((", at) and inner + 1 == outer else None


def temp_folder(inner):
    """The path `mktemp` would print, close enough to know which disk it is on. None if this is not mktemp."""
    words = inner.replace('"', "").replace("'", "").split()
    if words[:1] != ["mktemp"]:
        return None
    base, given = tempfile.gettempdir(), [w for w in words[1:] if not w.startswith("-")]
    if "-p" in words[:-1]:
        base = words[words.index("-p") + 1]
        given.remove(base)
    elif given and "-t" not in words:
        return given[-1]
    return os.path.join(base, "mktemp-folder")


def substitution(text, at):
    """Read `$...` or a backtick at this position. Returns (text for the word, commands inside or None, next position)."""
    if text[at] == "`":
        end = text.index("`", at + 1)
        inner = text[at + 1:end]
        end += 1
    elif text.startswith("$((", at):
        return UNKNOWN, None, closing(text, at + 2) + 1
    elif text.startswith("$(", at):
        end = closing(text, at + 2)
        inner = text[at + 2:end]
        end += 1
    elif text.startswith("${", at):
        end = text.index("}", at) + 1
        simple = VARIABLE.fullmatch(text[at:end])
        return (simple[0] if simple else UNKNOWN), None, end
    else:
        name = VARIABLE.match(text, at)
        if name:
            return name[0], None, name.end()
        special = at + 1 < len(text) and text[at + 1] in "$!?#@*-0123456789"
        return (UNKNOWN, None, at + 2) if special else (HIDE["$"], None, at + 1)
    if inner.strip() == "pwd":
        return HERE, None, end
    made = temp_folder(inner)
    return (made, None, end) if made else (UNKNOWN, inner, end)


def scan(text):
    """Yield ("word", text), ("op", operator) and ("inside", commands in a substitution)."""
    at, word, heredocs, redirect, size = 0, None, [], False, len(text)
    while at < size:
        char = text[at]
        gap = char in " \t\r" or text.startswith("\\\n", at)
        operator = None if gap or char not in ";&|()\n" else OPERATOR.match(text, at)
        heredoc = HEREDOC.match(text, at) if char == "<" else None
        target = None if gap or operator or heredoc or char not in "<>&" else REDIRECT.match(text, at)
        if gap or operator or heredoc or target:
            if word is not None and not ((heredoc or target) and word.isdigit()):      # drop the 2 in 2>file
                if not redirect:
                    yield "word", word
                redirect = False
            word = None
        if operator and operator[0] == "(" and arithmetic(text, at):
            at = arithmetic(text, at)
        elif gap:
            at += 2 if char == "\\" else 1
        elif operator:
            at = operator.end()
            yield "op", operator[0]
            if operator[0] == "\n":
                for name in heredocs:
                    end = re.compile(r"^\t*" + re.escape(name) + r"[ \t]*$", re.M).search(text, at)
                    at = min(end.end() + 1, size) if end else size
                heredocs = []
        elif heredoc:
            name = re.compile(r"""(?:\\.|'[^']*'|"[^"]*"|[^\s;&|()<>'"\\])+""").match(text, heredoc.end())
            if not name:
                raise ValueError("heredoc without a name")
            heredocs.append(re.sub(r"[\\'\"]", "", name[0]))
            at = name.end()
        elif target:
            at, redirect = target.end(), True
        elif char == "#" and word is None:
            at = text.find("\n", at)
            at = size if at < 0 else at
        else:
            word = word or ""
            if char == "\\":
                word += HIDE.get(text[at + 1:at + 2], text[at + 1:at + 2])
                at += 2
            elif char == "'" or text.startswith("$'", at):
                quote = (SINGLE if char == "'" else ESCAPED).match(text, at)
                if not quote:
                    raise ValueError("no closing quote")
                word += "".join(HIDE.get(c, c) for c in quote[1])
                at = quote.end()
            elif char == '"':
                at += 1
                while text[at:at + 1] != '"':
                    if at >= size:
                        raise ValueError("no closing quote")
                    plain = QUOTED.match(text, at)
                    if plain:
                        word, at = word + plain[0], plain.end()
                    elif text[at] == "\\":
                        after = text[at + 1:at + 2]
                        word += HIDE.get(after, after) if after in '"\\$`' else "" if after == "\n" else "\\" + after
                        at += 2
                    else:
                        piece, inside, at = substitution(text, at)
                        word += piece
                        if inside:
                            yield "inside", inside
                at += 1
            elif char in "$`":
                piece, inside, at = substitution(text, at)
                word += piece
                if inside:
                    yield "inside", inside
            elif char in "<>":                  # process substitution, <(...)
                end = closing(text, at + 2)
                yield "inside", text[at + 2:end]
                word, at = word + UNKNOWN, end + 1
            else:
                plain = PLAIN.match(text, at)
                word, at = word + (plain[0] if plain else char), plain.end() if plain else at + 1
    if word is not None and not redirect:
        yield "word", word


class Shell:
    """The folder and variables at one point in a command."""

    def __init__(self, cwd, names=None, depth=0):
        self.cwd, self.old, self.stack, self.names, self.depth = cwd, None, [], dict(names or {}), depth

    def expand(self, word):
        """Every value the word can have. A loop variable has several."""
        parts, last = [], 0
        for match in VARIABLE.finditer(word):
            name = match[1] or match[2]
            known = [self.cwd or UNKNOWN] if name == "PWD" else self.names.get(name)
            if known is None:
                known = [os.environ[name]] if name in os.environ else [UNKNOWN]
            parts += [[word[last:match.start()]], known]
            last = match.end()
        parts.append([word[last:]])
        found = []
        for choice in itertools.islice(itertools.product(*parts), 200):
            text = "".join(choice).replace(HERE, self.cwd or UNKNOWN)
            if len(text) > LONGEST and len(parts) > 1:      # a="$a$a" can double forever
                text = UNKNOWN
            text = os.path.expanduser(text) if text.startswith("~") else text
            found.append("".join(SHOW.get(c, c) for c in text) if any(c in text for c in SHOW) else text)
        return found

    def assign(self, words):
        """Take leading NAME=value words. Returns the rest."""
        while words and ASSIGN.match(words[0]):
            name, value = ASSIGN.match(words[0]).groups()
            self.names[name] = self.expand(value)
            words = words[1:]
        return words

    def unwrap(self, words):
        """Drop keywords, assignments and wrappers, so the first word is the program."""
        through_xargs = False
        while words:
            words = self.assign(words)
            if not words:
                break
            name = os.path.basename(words[0])
            if words[0] in KEYWORDS:
                words = words[1:]
            elif name in ("export", "declare", "local", "readonly", "typeset"):
                self.assign([w for w in words[1:] if ASSIGN.match(w)])
                return []
            elif name in WRAPPERS:
                valued, rest = WRAPPERS[name].split(), words[1:]
                while rest and (rest[0].startswith("-") or (name in ("env", "sudo") and ASSIGN.match(rest[0]))):
                    rest = rest[2:] if rest[0] in valued else rest[1:]
                words = rest[1:] if name == "timeout" else rest
                through_xargs = through_xargs or name == "xargs"
            else:
                break
        return words + [UNKNOWN] if words and through_xargs else words

    def simple(self, words):
        """Yield (program and arguments, folder) for one simple command. `cd` changes the folder and is yielded too."""
        while words and words[0] in KEYWORDS:
            words = words[1:]
        if words[:1] == ["for"] and len(words) > 1:
            self.names[words[1]] = [v for w in words[3:] for v in self.expand(w)] or [UNKNOWN]
            return
        words = self.unwrap(words)
        if not words or words[0] in ("case", "select", "function"):
            return
        ready = [value for word in words for value in self.expand(word)]
        head = os.path.basename(ready[0])
        inner = None
        if head == "eval":
            inner = " ".join(ready[1:])
        elif head in SHELLS:
            flag = next((i for i, w in enumerate(ready) if re.match(r"^-[a-z]*c$", w)), None)
            inner = ready[flag + 1] if flag and flag + 1 < len(ready) else None
        if inner is not None:
            if self.depth < 4:
                yield from commands(inner, self.cwd, self.names, self.depth + 1)
        elif head in ("cd", "pushd"):
            target = next((w for w in ready[1:] if w == "-" or not w.startswith("-")), os.path.expanduser("~"))
            before = self.cwd
            if target == "-":
                self.cwd = self.old
            elif UNKNOWN in target or not (self.cwd or os.path.isabs(target)):
                self.cwd = None
            else:
                self.cwd = os.path.normpath(os.path.join(self.cwd or "/", target))
            self.old = before
            yield [head], self.cwd
        elif head == "popd":
            self.cwd, self.old = self.old, self.cwd
            yield [head], self.cwd
        else:
            yield [head] + ready[1:], self.cwd


def commands(text, cwd, names=None, depth=0):
    """Yield (program and arguments, folder it runs in) for each command, in order."""
    shell, words = Shell(cwd, names, depth), []
    for kind, value in itertools.chain(scan(text), [("op", ";")]):
        if kind == "word":
            words.append(value)
        elif kind == "inside":
            if depth < 4:
                yield from commands(value, shell.cwd, shell.names, depth + 1)
        else:
            if words:
                yield from shell.simple(words)
                words = []
            if value == "(":
                shell.stack.append((shell.cwd, shell.old, dict(shell.names)))
            elif value == ")" and shell.stack:
                shell.cwd, shell.old, shell.names = shell.stack.pop()
