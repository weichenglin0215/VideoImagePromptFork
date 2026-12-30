// 在畫面出現前套用選好的配色，免得深色模式先閃一下白色。空白表示跟隨系統。
try { document.documentElement.style.colorScheme = JSON.parse(localStorage.getItem("layout"))?.theme || ""; } catch { /* 存檔壞掉就用預設 */ }
