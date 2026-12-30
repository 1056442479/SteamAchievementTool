const fs=require("node:fs"),assert=require("node:assert/strict"),vm=require("node:vm");
const html=fs.readFileSync("ui/index.html","utf8");
const script=html.split("<script>")[1].split("</script>")[0];
new vm.Script(script);
const elements=new Map();
function element(id){
 if(!html.includes('id="'+id+'"')) throw new Error("missing "+id);
 if(!elements.has(id))elements.set(id,{value:"",checked:true,scrollTop:0,clientHeight:670,addEventListener(){},style:{},classList:{add(){},remove(){},toggle(){}}});
 return elements.get(id);
}
const c=vm.createContext({window:{__TAURI__:{core:{},event:{}}},document:{getElementById:element,querySelector:()=>null},ResizeObserver:class{observe(){}},localStorage:{getItem(){}}});
const run=src=>vm.runInContext(src,c);
run(script.slice(0,script.lastIndexOf("    boot().catch")));
run('STATE.games=Array.from({length:5000},(_,i)=>({appid:i+1,name:"Game "+(i+1),assets:{icon_small:""},risk_level:"pending"}));renderGameList()');
const list=element("game-list");
assert.equal((list.innerHTML.match(/class="game-item/g)||[]).length,19);
assert.ok(list.innerHTML.includes("Game 1<"));
list.scrollTop=4990*67;
run("paintWindow()");
assert.ok(list.innerHTML.includes("Game 5000<"));
element("game-search").value="Game 4123";
run("renderGameList()");
assert.equal(element("lib-count").textContent,"01");
assert.ok(list.innerHTML.includes("Game 4123<"));
element("game-search").value="xxxx";
run("renderGameList()");
assert.ok(list.innerHTML.includes("没有匹配"));
console.log("5000 games: window, end scroll, search and empty state passed");
async function selectionAndScan(){
 const replies=new Map(),batches=[];
 const invoke=(cmd,args)=>{
   if(cmd==="get_game_detail")return new Promise(resolve=>replies.set(args.appid,resolve));
   if(cmd==="check_risks"){
     batches.push(args.ids);
     return Promise.resolve(args.ids.map(appid=>({appid,risk_level:"unknown",risk_label:"未核实"})));
   }
   throw Error(cmd);
 };
 const sandbox=vm.createContext({document:c.document,ResizeObserver:c.ResizeObserver,localStorage:c.localStorage,window:{__TAURI__:{core:{invoke},event:{}}},setTimeout});
 const use=src=>vm.runInContext(src,sandbox);
 use(script.slice(0,script.lastIndexOf("    boot().catch")));
 element("game-search").value="";
 use('STATE.games=Array.from({length:20},(_,i)=>({appid:i+1,name:"Orbit "+(i+1),assets:{icon_small:""},risk_level:"pending"}))');
 const first=use("selectGame(1)"),second=use("selectGame(15)");
 replies.get(15)({achievements:[],message:"NEW"});
 await second;
 replies.get(1)({achievements:[],message:"OLD"});
 await first;
 assert.match(element("status-msg").textContent,/NEW/);
 assert.match(element("game-hero").innerHTML,/Orbit 15/);
 await use("checkRisks(0)");
 assert.equal(batches[0][0],15);
 assert.equal(new Set(batches.flat()).size,20);
 assert.ok(batches.every(ids=>ids.length<=8));
 assert.match(element("game-hero").innerHTML,/未核实/);
 assert.equal(element("risk-progress").textContent,"检测完成");
 console.log("Out-of-order selection, priority, risk batches and status passed");
}
selectionAndScan().catch(e=>{console.error(e);process.exitCode=1});

// A tall achievement list must scroll instead of shrinking the cards.
const cardRule=html.match(/\.ach-row\s*\{([^}]*)\}/)[1];
assert.match(cardRule,/flex:\s*0 0 auto/);
assert.match(cardRule,/min-height:\s*68px/);
assert.match(html,/#ach-list\s*\{[^}]*overflow-y:\s*auto/);
run('STATE.achievements=Array.from({length:55},(_,i)=>({api_name:"Quest_"+i,display_name:"任务 "+i,description:"长描述".repeat(40),unlocked:true}));renderAchievements()');
const cards=element("ach-list");
assert.equal((cards.innerHTML.match(/class="ach-row /g)||[]).length,55);
assert.ok(cards.innerHTML.includes("任务 54"));
assert.ok(cards.innerHTML.includes("长描述".repeat(40)));
run('STATE.achFilter="locked";renderAchievements()');
assert.ok(!cards.innerHTML.includes('class="ach-row '));
console.log("55 achievement cards, descriptions, filters and scroll CSS passed");

const vaultMarkup=html.split('id="view-saves"')[1].split('id="view-cloud"')[0];
for(const label of ["创建备份","打开备份目录","返回游戏库","存档路径","文件数","修改时间","备份名称","创建时间","状态","操作"])assert.ok(vaultMarkup.includes(label),label);
assert.doesNotMatch(vaultMarkup,/CREATE_SNAPSHOT|OPEN_DIR|RETURN|SOURCE_NODES|SNAPSHOT_ARCHIVE|>[A-Z_]+<\/th>/);
console.log("Chinese save vault labels passed");
