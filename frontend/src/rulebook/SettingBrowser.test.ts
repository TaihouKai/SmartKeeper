import { describe, expect, it } from "vitest";
import { search } from "./SettingBrowser";

const node = (id: string, name: string, more: { aliases?: string[]; text?: string } = {}) => ({
  id,
  kind: "concept",
  name,
  aliases: more.aliases ?? [],
  gist: "",
  text: more.text ?? "",
  premise: "",
  parts: [],
});

describe("setting search", () => {
  it("puts the exact name first, then names and other names, then text", () => {
    const nodes = [
      node("master", "法师", { text: "手持法杖。" }),
      node("spell", "法杖"),
      node("transfer", "法杖转移"),
      node("seal", "刻印", { aliases: ["法杖的刻印"] }),
    ];
    expect(search(nodes, "法杖").map((n) => n.id)).toEqual(["spell", "transfer", "seal", "master"]);
    expect(search(nodes, "不存在")).toEqual([]);
  });
});
