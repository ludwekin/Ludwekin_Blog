import fs from "node:fs";

const url = process.env.VIEWS_API || "https://7771212.xyz/api/views";
try {
	const res = await fetch(url);
	if (!res.ok) throw new Error(`HTTP ${res.status}`);
	const data = await res.json();
	const list = Object.entries(data.views || {})
		.map(([path, views]) => ({
			slug: String(path).replace(/^\/posts\//, "").replace(/\/$/, ""),
			views: Number(views) || 0,
		}))
		.filter((x) => x.slug)
		.sort((a, b) => b.views - a.views);
	fs.writeFileSync("src/data/post-views.json", JSON.stringify(list, null, 2) + "\n");
	console.log(`post-views.json updated: ${list.length} posts`);
} catch (error) {
	console.warn(`skip views sync: ${error.message}`);
}
