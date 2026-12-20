export type SourceFile = { path: string; content: string };
const excluded = /^(\.|__pycache__$|node_modules$|venv$|dist$|build$|target$|coverage$)/i;
const binary = /\.(?:pem|key|p12|pfx|crt|db|sqlite3?|png|jpe?g|bmp|gif|webp|ico|avif|pdf|jar|woff2?|ttf|eot|otf|pyc|o|bin|exe|dylib|dll|so|wasm|gz|zip|tar|mp[34]|mov|wav|class|docx?|xlsx?)$/i;

export async function readSources(files: File[]) {
  const sources: SourceFile[] = [];
  let total = 0;
  const root = files.find(f => f.webkitRelativePath)?.webkitRelativePath.split("/")[0];
  const decoder = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true });
  for (const file of files) {
    const path = file.webkitRelativePath?.split("/").slice(1).join("/") || file.name;
    if (file.size > 1_000_000 || binary.test(path) || path.split("/").some(part => excluded.test(part))) continue;
    if (sources.length >= 1000 || total + file.size > 12 * 1024 * 1024) {
      throw new Error("项目超过 1000 个文件或 12 MiB，请选择较小的子目录。");
    }
    const bytes = await file.arrayBuffer();
    let content: string;
    try { content = decoder.decode(bytes); } catch { continue; }
    if (content.includes("\0")) continue;
    sources.push({ path, content });
    total += file.size;
  }
  if (!sources.length) throw new Error("没有可导入的 UTF-8 文本文件，请重新选择。");
  return { root, sources, skipped: files.length - sources.length };
}
