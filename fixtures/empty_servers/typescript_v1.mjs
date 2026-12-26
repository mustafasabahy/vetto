// A correct server that offers nothing, on @modelcontextprotocol/sdk 1.x. vetto must find nothing.
// usage: node typescript_v1.mjs [bare|declared]   declared: the capabilities are there, and every list is empty
// Copy it next to the node_modules folder that holds the SDK: Node resolves imports from the file's own folder.
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { ListPromptsRequestSchema, ListResourcesRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";

const declared = process.argv.includes("declared");
const server = new Server({ name: "empty", version: "1.0.0" },
  { capabilities: declared ? { tools: {}, resources: {}, prompts: {} } : {} });
if (declared) {
  server.setRequestHandler(ListToolsRequestSchema, async () => ({ tools: [] }));
  server.setRequestHandler(ListResourcesRequestSchema, async () => ({ resources: [] }));
  server.setRequestHandler(ListPromptsRequestSchema, async () => ({ prompts: [] }));
}
await server.connect(new StdioServerTransport());
