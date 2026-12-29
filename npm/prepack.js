// Put the skills and the license into the package: npm only packs its own folder.
"use strict";
const fs = require("fs");
const path = require("path");

const skills = path.join(__dirname, "skills");
fs.rmSync(skills, { recursive: true, force: true });
fs.cpSync(path.join(__dirname, "..", "plugins", "reqkb", "skills"), skills, { recursive: true });
fs.copyFileSync(path.join(__dirname, "..", "LICENSE"), path.join(__dirname, "LICENSE"));
