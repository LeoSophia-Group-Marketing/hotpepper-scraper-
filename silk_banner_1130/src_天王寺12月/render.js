const { chromium } = require('playwright');
(async()=>{const b=await chromium.launch();const p=await b.newPage({viewport:{width:2048,height:2048},deviceScaleFactor:1});
await p.goto('file://'+process.cwd()+'/sq.html',{waitUntil:'networkidle'});await p.evaluate(()=>document.fonts.ready);await p.screenshot({path:'sq.png'});await b.close();})();
