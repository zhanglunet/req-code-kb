#!/usr/bin/env node
// Installs the reqkb skills and the reqkb command. Any other command goes to the installed reqkb.
"use strict";
const fs = require("fs");
const os = require("os");
const path = require("path");
const { spawnSync } = require("child_process");

const ROOT = path.resolve(__dirname, "..");
const VERSION = require(path.join(ROOT, "package.json")).version;
const SKILLS = path.join(ROOT, "skills");
const MANIFEST = ".reqkb-manifest.json"; // which skills are ours, so only those are replaced or removed
const WINDOWS = process.platform === "win32";
const TARGETS = {
  claude: ".claude/skills",
  cursor: ".cursor/skills",
  codex: ".agents/skills",
  agents: ".agents/skills",
};
const PACKAGES = ["reqkb[languages]", "reqkb"]; // the second when there is no parser for this machine
const LOCAL_BIN = path.join(os.homedir(), ".local", "bin");
const VENV = path.join(os.homedir(), ".local", "share", "reqkb-venv"); // without uv and pipx

const USAGE = `码需知 reqkb ${VERSION}

用法：
  npx reqkb install   [--target claude|cursor|codex|agents] [--project [目录]] [--skills-only] [--force] [--dry-run]
  npx reqkb uninstall [--target claude|cursor|codex|agents] [--project [目录]] [--dry-run]

  --target       装给哪个 AI 工具，默认 claude
  --project      只装到这个项目，不写目录就是当前目录；不加就装给自己的所有项目
  --skills-only  只装技能，不装 reqkb 命令
  --force        覆盖不是它装的同名技能
  --dry-run      只说会做什么，不改任何文件

其他命令（例如 impact、chain）会转给已经装好的 reqkb。
说明：https://github.com/zhanglunet/req-code-kb/blob/main/docs/skills.md`;

class Problem extends Error {}

function parse(args) {
  const opts = { target: "claude" };
  while (args.length) {
    const arg = args.shift();
    if (arg === "--target") {
      opts.target = args.shift();
      if (!Object.hasOwn(TARGETS, opts.target ?? "")) throw new Problem(`--target 只能是 ${Object.keys(TARGETS).join("、")}`);
    } else if (arg === "--project") {
      opts.project = path.resolve(args.length && !args[0].startsWith("--") ? args.shift() : ".");
      if (!fs.existsSync(opts.project)) throw new Problem(`没有这个目录：${opts.project}`);
    } else if (arg === "--skills-only") opts.skillsOnly = true;
    else if (arg === "--force") opts.force = true;
    else if (arg === "--dry-run") opts.dryRun = true;
    else throw new Problem(`不认识的选项：${arg}。运行 npx reqkb --help 看用法`);
  }
  opts.dest = path.join(opts.project || os.homedir(), TARGETS[opts.target]);
  opts.say = (text) => console.log((opts.dryRun ? "[只预览] " : "") + text);
  return opts;
}

function ours(dest) {
  try {
    const { skills } = JSON.parse(fs.readFileSync(path.join(dest, MANIFEST), "utf8"));
    // The names become paths to delete.
    return skills.filter((name) => /^reqkb-[a-z]+$/.test(name));
  } catch {
    return [];
  }
}

function installSkills(opts) {
  const before = ours(opts.dest);
  const now = new Set(before);
  const names = fs.readdirSync(SKILLS).sort();
  for (const name of names) {
    const to = path.join(opts.dest, name);
    if (fs.existsSync(to) && !before.includes(name) && !opts.force) {
      opts.say(`跳过技能 ${name}：${to} 已经有了，加 --force 可以覆盖`);
      continue;
    }
    opts.say(`${before.includes(name) ? "更新" : "安装"}技能 ${name}：${to}`);
    now.add(name);
    if (opts.dryRun) continue;
    fs.rmSync(to, { recursive: true, force: true });
    fs.cpSync(path.join(SKILLS, name), to, { recursive: true });
  }
  // A skill that this version no longer has.
  for (const name of before.filter((n) => !names.includes(n))) {
    opts.say(`删除不再提供的技能 ${name}`);
    now.delete(name);
    if (!opts.dryRun) fs.rmSync(path.join(opts.dest, name), { recursive: true, force: true });
  }
  if (!opts.dryRun && now.size) {
    fs.writeFileSync(path.join(opts.dest, MANIFEST), JSON.stringify({ version: VERSION, skills: [...now].sort() }) + "\n");
  }
}

// The Python command, not this script under the same name (`npm i -g reqkb`).
function findCommand() {
  const file = WINDOWS ? "reqkb.exe" : "reqkb";
  for (const dir of [...(process.env.PATH || "").split(path.delimiter), LOCAL_BIN]) {
    if (!dir) continue;
    const found = path.join(dir, file);
    try {
      if (!fs.statSync(found).isFile()) continue;
      if (WINDOWS || !/^#!.*\bnode\b/.test(fs.readFileSync(found, "latin1").split("\n", 1)[0])) return found;
    } catch {
      // Not there, or a broken link.
    }
  }
  return null;
}

function works(command, args) {
  return spawnSync(command, args, { stdio: "ignore" }).status === 0;
}

function run(command, args) {
  console.log(`运行 ${command} ${args.join(" ")}`);
  return spawnSync(command, args, { stdio: "inherit" }).status === 0;
}

function findPython() {
  const recent = "import sys; sys.exit(sys.version_info < (3, 10))";
  return ["python3", "python3.14", "python3.13", "python3.12", "python3.11", "python3.10", "python"]
    .find((python) => works(python, ["-c", recent]));
}

function installCommand(opts) {
  const found = findCommand();
  if (found) {
    opts.say(`reqkb 命令已经有了：${found}`);
    return;
  }
  let how, install;
  if (works("uv", ["--version"])) {
    how = "uv";
    install = (name) => run("uv", ["tool", "install", name]);
  } else if (works("pipx", ["--version"])) {
    how = "pipx";
    install = (name) => run("pipx", ["install", name]);
  } else {
    const python = !WINDOWS && findPython();
    if (!python) {
      throw new Problem("技能装好了，但 reqkb 命令还没有装：没有找到 uv、pipx" + (WINDOWS ? "" : " 或 Python 3.10 以上") +
        "。\n先装 uv（https://docs.astral.sh/uv/），再运行一次同样的命令");
    }
    how = `${python}，放在 ${VENV}`;
    install = (name) => run(python, ["-m", "venv", VENV]) && run(path.join(VENV, "bin", "python"), ["-m", "pip", "install", "--quiet", name]);
  }
  opts.say(`安装 reqkb 命令，用 ${how}`);
  if (opts.dryRun) return;
  if (!PACKAGES.some(install)) throw new Problem("技能装好了，但 reqkb 命令没有装上，原因见上面的输出");
  if (how.includes(VENV)) {
    const link = path.join(LOCAL_BIN, "reqkb");
    fs.mkdirSync(LOCAL_BIN, { recursive: true });
    fs.rmSync(link, { force: true }); // only a broken link can be here, or findCommand had found it
    fs.symlinkSync(path.join(VENV, "bin", "reqkb"), link);
  }
}

function install(opts) {
  installSkills(opts);
  if (!opts.skillsOnly) installCommand(opts);
  if (opts.dryRun) return;
  const onPath = (process.env.PATH || "").split(path.delimiter).includes(LOCAL_BIN);
  if (!opts.skillsOnly && !onPath && findCommand()?.startsWith(LOCAL_BIN)) {
    console.log(`终端里还找不到 reqkb：把 ${LOCAL_BIN} 加进 PATH，再重开终端`);
  }
  console.log("好了。重开 AI 工具，在项目里问它：改这个接口会影响谁？");
}

function uninstall(opts) {
  const names = ours(opts.dest);
  if (!names.length) opts.say(`${opts.dest} 里没有它装的技能`);
  for (const name of names) {
    opts.say(`删除技能 ${name}`);
    if (!opts.dryRun) fs.rmSync(path.join(opts.dest, name), { recursive: true, force: true });
  }
  if (!opts.dryRun) fs.rmSync(path.join(opts.dest, MANIFEST), { force: true });
  const command = findCommand();
  if (command) {
    const how = fs.existsSync(VENV) ? `rm -r "${VENV}" "${path.join(LOCAL_BIN, "reqkb")}"` : "uv tool uninstall reqkb 或 pipx uninstall reqkb";
    console.log(`reqkb 命令还在：${command}。别的项目可能在用；不要了就运行 ${how}`);
  }
}

function main(args) {
  const [command, ...rest] = args;
  if (command === "install") return install(parse(rest));
  if (command === "uninstall") return uninstall(parse(rest));
  const python = findCommand();
  if (!python && command && !["-h", "--help", "--version"].includes(command)) {
    throw new Problem("还没有装 reqkb 命令，先运行 npx reqkb install");
  }
  if (!python || !command || command === "-h" || command === "--help") {
    console.log(command === "--version" ? VERSION : USAGE);
    return;
  }
  process.exitCode = spawnSync(python, args, { stdio: "inherit" }).status ?? 1;
}

try {
  main(process.argv.slice(2));
} catch (error) {
  if (!(error instanceof Problem)) throw error;
  console.error(`reqkb: ${error.message}`);
  process.exitCode = 1;
}
