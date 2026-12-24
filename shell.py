"""Read a shell command well enough to see which programs it runs, in which folder and on what.

It is not a shell and runs nothing. It follows quotes, comments, heredocs, subshells, `cd`, plain variables, simple
`for` loops, command substitution, `bash -c`, `eval`, `xargs` and wrappers such as `sudo` and `timeout`.
Text that only the real shell could know becomes UNKNOWN.
"""
import itertools
import os
import re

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
NAME = r"""(?:\\.|'[^']*'|"[^"]*"|[^\s;&|()<>'"\\])+"""       # the word that ends a heredoc
SKIP = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|[()\n]|(?<!<)<<(?!<)-?[ \t]*(%s)""" % NAME, re.S)
BRACES = re.compile(r"\{([^{}]*,[^{}]*|-?\d+\.\.-?\d+)\}")
OPEN, COMMA, SHUT = "\ue003", "\ue004", "\ue005"         # braces that are not quoted, as in {a,b}
PRIVATE = re.compile("[\ue000-\uf8ff]")
SOURCES = {}            # the text of each substitution, by the character that follows its UNKNOWN
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|([A-Za-z_]\w*))")
ASSIGN = re.compile(r"^([A-Za-z_]\w*)\+?=(.*)$", re.S)


def closing(text, start):
    """The position of the parenthesis that closes one opened just before start."""
    depth, names, match = 1, [], SKIP.search(text, start)
    while match:
        after = match.end()
        depth += {"(": 1, ")": -1}.get(match[0], 0)
        if not depth:
            return match.start()
        if match[1]:
            names.append(match[1])
        elif match[0] == "\n":
            for name in names:
                after = heredoc_end(text, after, name)[1]
            names = []
        match = SKIP.search(text, after)
    raise ValueError("no closing parenthesis")


def heredoc_end(text, at, name):
    """Where the body of a heredoc ends, and where the text after it starts. Both are `at` if it never ends."""
    end = re.compile(r"^\t*" + re.escape(re.sub(r"[\\'\"]", "", name)) + r"[ \t]*$", re.M).search(text, at)
    return (end.start(), min(end.end() + 1, len(text))) if end else (at, at)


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
    base, given = os.environ.get("TMPDIR", "/tmp"), [w for w in words[1:] if not w.startswith("-")]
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
        if text[at + 1:at + 2] in ("$", "!"):       # a process number that belongs to this command
            return HIDE["$"] + (HIDE["$"] if text[at + 1] == "$" else "!"), None, at + 2
        special = at + 1 < len(text) and text[at + 1] in "?#@*-0123456789"
        return (UNKNOWN, None, at + 2) if special else (HIDE["$"], None, at + 1)
    if inner.strip() == "pwd":
        return HERE, None, end
    made = temp_folder(inner)
    if made:
        return made, None, end
    mark = chr(0xe100 + len(SOURCES) % 4000)
    SOURCES[mark] = inner
    return UNKNOWN + mark, inner, end


def scan(text):
    """Yield ("word", text), ("op", operator), ("inside", commands in a substitution) and ("heredoc", its text)."""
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
                    end, after = heredoc_end(text, at, name)
                    yield "heredoc", text[at:end]
                    at = after if after > at else size
                heredocs = []
        elif heredoc:
            name = re.compile(NAME).match(text, heredoc.end())
            if not name:
                raise ValueError("heredoc without a name")
            heredocs.append(name[0])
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
                word, at = word + (braces(plain[0]) if plain else char), plain.end() if plain else at + 1
    if word is not None and not redirect:
        yield "word", word


def braces(text):
    """Mark {a,b} and {1..3} so that `Shell.expand` can tell them from quoted ones."""
    while "{" in text:
        match = BRACES.search(text)
        if not match:
            break
        inner, ends = match[1], [int(n) for n in re.findall(r"^-?\d+|(?<=\.\.)-?\d+$", match[1])] if ".." in match[1] else []
        if len(ends) == 2 and "," not in inner:
            inner = ",".join(str(n) for n in range(min(ends), max(ends) + 1)[:100])
        text = text[:match.start()] + OPEN + inner.replace(",", COMMA) + SHUT + text[match.end():]
    return text


def unbrace(word):
    """Every word that {a,b} stands for."""
    match = re.search(f"{OPEN}([^{OPEN}{SHUT}]*){SHUT}", word)
    if len(word) > LONGEST:
        return [UNKNOWN]
    if not match:
        return [word]
    return [w for part in match[1].split(COMMA) for w in unbrace(word[:match.start()] + part + word[match.end():])][:200]


class Shell:
    """The folder and variables at one point in a command."""

    def __init__(self, cwd, names=None, depth=0):
        self.cwd, self.old, self.stack, self.names, self.depth = cwd, None, [], dict(names or {}), depth

    def expand(self, word):
        """Every value the word can have. A loop variable has several, and so has {a,b}."""
        if OPEN in word:
            return [value for each in unbrace(word) for value in self.expand(each)][:200]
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
    if not depth:
        SOURCES.clear()
        text = PRIVATE.sub("?", text)
    shell, words, line, ended = Shell(cwd, names, depth), [], [], False
    for kind, value in itertools.chain(scan(text), [("op", ";")]):
        if kind == "word":
            line, ended = [] if ended else line, False
            words.append(value)
        elif kind == "heredoc":
            if depth < 4 and any(ready[0] in SHELLS and all(w.startswith("-") for w in ready[1:]) for ready in line):
                yield from commands(value, shell.cwd, shell.names, depth + 1)       # bash <<EOF runs its text
        elif kind == "inside":
            if depth < 4:
                yield from commands(value, shell.cwd, shell.names, depth + 1)
        else:
            if words:
                for ready, where in shell.simple(words):
                    line.append(ready)
                    yield ready, where
                words = []
            ended = ended or value == "\n"
            if value == "(":
                shell.stack.append((shell.cwd, shell.old, dict(shell.names)))
            elif value == ")" and shell.stack:
                shell.cwd, shell.old, shell.names = shell.stack.pop()


# --- reading arguments -----------------------------------------------------------------------------------

# Options that take a value in the next word, so `git clone --depth 1 URL DIR` is read correctly.
VALUED = {"git": "-c --git-dir --work-tree --namespace", "git checkout": "-b -B --orphan --conflict", "git worktree": "-b -B --reason --expire",
          "git clone": "--depth -b --branch -o --origin -u --upload-pack -c --config -j --jobs --reference --reference-if-able "
                       "--separate-git-dir --template --filter --shallow-since --shallow-exclude --server-option",
          "git switch": "-c -C --create --force-create --orphan --conflict", "git restore": "-s --source --conflict --pathspec-from-file",
          "git reset": "--pathspec-from-file", "git clean": "-e --exclude", "git push": "-o --push-option --repo --receive-pack --exec",
          "git stash": "-m --message", "rsync": "-e --rsh -f --filter --exclude --include --exclude-from --include-from --files-from",
          "python": "--prompt --upgrade-deps", "virtualenv": "-p --python --prompt", "uv": "-p --python --prompt",
          "cp": "-S --suffix", "mv": "-S --suffix", "gh": "-u --upstream-remote-name", "cargo": "-p --package -j --jobs --features --target"}
FOLDER = {"git": "-C", "npm": "--prefix -C", "pnpm": "--dir -C", "yarn": "--cwd", "bun": "--cwd", "uv": "--directory --project"}


def operands(head, args, cwd):
    """Arguments that are not options or option values, and the folder the command works in."""
    kind, plain, words, options = "python" if head.startswith("python") else head, [], iter(args), True
    for word in words:
        kind = f"git {plain[0]}" if kind == "git" and plain else kind       # the options before and after `git push` differ
        name, _, value = word.partition("=")
        if options and word == "--":
            options = False
        elif options and name in FOLDER.get(kind, "").split():
            value = value or next(words, UNKNOWN)
            cwd = None if UNKNOWN in value else os.path.join(cwd or "/", value)
        elif options and word in VALUED.get(kind, "").split():
            next(words, None)
        elif word and not (options and word.startswith("-")):
            plain.append(word)
    return plain, cwd


def letters(args):
    return "".join(a[1:] for a in args if re.match(r"^-[A-Za-z]+$", a))


def paths(words, cwd, links=True):
    """Real paths for these words, with globs expanded. Unknown ones are left out, and links too without `links`."""
    found = []
    for word in words:
        if UNKNOWN in word or not (cwd or os.path.isabs(word)):
            continue
        word = os.path.join(cwd or "/", word)
        if re.search(r"[*?[]", word):
            import glob     # loaded only when needed, to keep every other start fast
            found += glob.glob(word)
        else:
            found.append(word)
    return [os.path.realpath(p) for p in found if links or p.endswith("/") or not os.path.islink(p)]
