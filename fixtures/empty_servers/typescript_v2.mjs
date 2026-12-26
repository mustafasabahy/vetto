// A correct server that offers nothing, on @modelcontextprotocol/server 2.x. vetto must find nothing.
// usage: node typescript_v2.mjs [bare|declared]   declared: the capabilities are there, and every list is empty
// Copy it next to the node_modules folder that holds the SDK: Node resolves imports from the file's own folder.
import { McpServer } from "@modelcontextprotocol/server";
import { serveStdio } from "@modelcontextprotocol/server/stdio";

const declared = process.argv.includes("declared");
serveStdio(() => {
  const mcp = new McpServer({ name: "empty", version: "1.0.0" },
    { capabilities: declared ? { tools: {}, resources: {}, prompts: {} } : {} });
  if (declared) {
    mcp.server.setRequestHandler("tools/list", async () => ({ tools: [] }));
    mcp.server.setRequestHandler("resources/list", async () => ({ resources: [] }));
    mcp.server.setRequestHandler("prompts/list", async () => ({ prompts: [] }));
  }
  return mcp;
});
