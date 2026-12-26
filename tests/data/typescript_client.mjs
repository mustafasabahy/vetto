// What the official TypeScript client says, for tests/test_lessons.py.
// usage: node typescript_client.mjs SDK formats '[["date","2026-12-26"], ...]'     one JSON array of booleans: is it accepted?
//        node typescript_client.mjs SDK calls COMMAND '["arg"]' '["tool"]'          one JSON object: tool -> "" or the error
import { pathToFileURL } from "node:url";
const [sdk, what, ...rest] = process.argv.slice(2);
const load = (path) => import(pathToFileURL(`${sdk}/dist/esm/${path}`));
if (what === "formats") {
  const { AjvJsonSchemaValidator } = await load("validation/ajv-provider.js");
  const v = new AjvJsonSchemaValidator();
  console.log(JSON.stringify(JSON.parse(rest[0]).map(([format, value]) => v.getValidator({ type: "string", format })(value).valid)));
} else {
  const { Client } = await load("client/index.js");
  const { StdioClientTransport } = await load("client/stdio.js");
  const client = new Client({ name: "test", version: "0" });
  await client.connect(new StdioClientTransport({ command: rest[0], args: JSON.parse(rest[1]), stderr: "ignore" }));
  await client.listTools();
  const said = {};
  for (const name of JSON.parse(rest[2])) said[name] = await client.callTool({ name, arguments: {} }).then(() => "", (e) => e.message);
  await client.close();
  console.log(JSON.stringify(said));
}
