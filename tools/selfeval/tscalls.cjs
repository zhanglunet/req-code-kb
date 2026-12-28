// Calls between functions of one repository, as the TypeScript compiler resolves them.
// node tscalls.cjs <repo> <typescript module dir> <tsconfig> <out> [only files under this folder]
const path = require("path"), fs = require("fs");
const [repo, tsdir, config, out, under = ""] = process.argv.slice(2);
const ts = require(tsdir);
const root = fs.realpathSync(repo) + "/";
const opts = ts.parseJsonConfigFileContent(ts.readConfigFile(config, ts.sys.readFile).config, { ...ts.sys, readDirectory: () => [] }, path.dirname(path.resolve(config)), undefined, path.resolve(config)).options;
opts.noEmit = true; opts.allowJs = false; opts.skipLibCheck = true; delete opts.incremental; delete opts.composite; opts.types = [];
const files = require("child_process").execSync("git ls-files", { cwd: repo, maxBuffer: 1e9 }).toString().split("\n")
  .filter(f => f.startsWith(under) && /\.tsx?$/.test(f) && !/\.d\.ts$|(^|\/)(tests?|e2e|__tests__|scripts)\/|\.(test|spec|stories)\./.test(f));
const prog = ts.createProgram(files.map(f => root + f), opts), ck = prog.getTypeChecker();
const rel = f => f.startsWith(root) && !f.includes("/node_modules/") ? f.slice(root.length) : null;
const line = n => { const s = n.getSourceFile(); return s.getLineAndCharacterOfPosition(n.getStart()).line + 1; };
const res = { calls: [], resolved: [], unresolved: 0, files: files.length };
for (const sf of prog.getSourceFiles()) {
  const p = rel(sf.fileName); if (!p || sf.isDeclarationFile || p.includes("generated/")) continue;
  const visit = n => {
    if (ts.isCallExpression(n) || ts.isNewExpression(n)) {
      const at = line(ts.isCallExpression(n) && ts.isPropertyAccessExpression(n.expression) ? n.expression.name : n);
      let d = ck.getResolvedSignature(n)?.declaration;
      let sym = ck.getSymbolAtLocation(ts.isPropertyAccessExpression(n.expression) ? n.expression.name : n.expression);
      if (sym && sym.flags & ts.SymbolFlags.Alias) sym = ck.getAliasedSymbol(sym);
      const decl = sym?.valueDeclaration || d;
      if (!decl) { res.unresolved++; res.resolved.push([p, at, false]); }
      else {
        res.resolved.push([p, at, true]);
        const body = x => x && (ts.isFunctionLike(x) && x.body || ts.isClassLike(x)) ? x : null;
        const held = x => body(x) || body(x && x.initializer);
        const fn = ts.isNewExpression(n) ? held(sym?.valueDeclaration) || held(d) : held(d) || held(sym?.valueDeclaration);
        const q = fn && rel(fn.getSourceFile().fileName);
        if (q && !q.includes("generated/")) {
          const named = fn.name || (ts.isConstructorDeclaration(fn) ? fn.parent.name : fn.parent && fn.parent.initializer === fn ? fn.parent.name : null);
          res.calls.push([p, at, line(n), q, line(named || fn), named ? named.getText() : "", ts.isNewExpression(n) ? "constructor" : ts.isMethodDeclaration(fn) && ts.isClassLike(fn.parent) ? "method" : "function"]);
        }
      }
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
}
fs.writeFileSync(out, JSON.stringify(res)); console.log(files.length, res.calls.length, res.resolved.length, res.unresolved);
