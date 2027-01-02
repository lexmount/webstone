const fs = require("node:fs");
const {NodeHtmlMarkdown} = require("node-html-markdown");
const config = require("../data/html-markdown.json");
if (require("node-html-markdown/package.json").version !== config.version) throw Error("Converter version mismatch");
const options = config.presets[process.argv[2]];
if (!options) throw Error("Unknown converter preset");
process.stdout.write(NodeHtmlMarkdown.translate(fs.readFileSync(0, "utf8"), options));
