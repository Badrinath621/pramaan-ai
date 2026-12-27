import { createServer } from "vite";
import react from "@vitejs/plugin-react";

export default async function setup() {
  const server = await createServer({
    // A request racing browser teardown must never reach the developer's API.
    configFile: false,
    plugins: [react()],
    server: { host: "localhost", port: 5175, strictPort: true },
    logLevel: "error",
  });
  await server.listen();
  return async () => server.close();
}
