// Copies the Next.js static export (out/) to ../frontend_dist, where the
// FastAPI application serves it (see backend/app/config.py: frontend_dist).
import { cpSync, existsSync, mkdirSync, readdirSync, rmSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const frontendDir = resolve(scriptDir, "..");
const outDir = join(frontendDir, "out");
const targetDir = resolve(frontendDir, "..", "frontend_dist");

if (!existsSync(join(outDir, "index.html"))) {
  console.error("No Next.js export found at frontend/out. Run `npm run build` first.");
  process.exit(1);
}

rmSync(targetDir, { recursive: true, force: true });
mkdirSync(targetDir, { recursive: true });
cpSync(outDir, targetDir, { recursive: true });

function countFiles(dir) {
  let total = 0;
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) total += countFiles(full);
    else total += 1;
  }
  return total;
}

console.log(`Exported ${countFiles(targetDir)} static files to ${targetDir}`);
