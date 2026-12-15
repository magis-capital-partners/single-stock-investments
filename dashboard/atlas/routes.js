// Keep links from the original standalone Atlas (e.g. /atlas/#1/16) usable.
const chapters = ["overview", "trace", "clock", "databases", "views", "api"];

export function atlasPath(target) {
  const [index, ...parts] = String(target).split("/");
  if (!/^[0-5]$/.test(index) || !parts.every((v) => /^[\w.-]+$/.test(v)))
    return "#/atlas";
  return ["#/atlas", chapters[index], ...parts].join("/");
}

export function atlasRoute(hash) {
  const [, , name, a, b] = hash.split("?")[0].split("/");
  const index = chapters.indexOf(name?.toLowerCase());
  return [index < 0 ? 6 : index, a, b];
}
