const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const path = require('path');
const file = path.join(__dirname, '../entry/src/main/ets/compat/DuckAi.ets');
const script=fs.readFileSync(file,'utf8').split('`')[1];
function setup(origin,loaded) {
 const modules={}, cache={};
 const require=id=>{if(!cache[id]){const module={exports:{}};modules[id](module,module.exports,require);cache[id]=module.exports;}return cache[id];};
 function factory(module){const getNewSegment=()=>{};module.exports={loadAnimation(options){return options;}};}
 const chunks=loaded?[[[1],{42:factory}]]:[];
 if(loaded) modules[42]=factory;
 chunks.push=function(chunk){Object.assign(modules,chunk[1]);if(chunk[2])chunk[2](require);return Array.prototype.push.call(this,chunk);};
 const window={webpackChunkddg:chunks};const context=vm.createContext({window,location:{origin}});
 vm.runInContext(script,context);
 if(!loaded) chunks.push([[2],{43:factory}]);
 return {context,window,chunks,library:require(loaded?42:43)};
}
for(const loaded of [true,false]){
 const x=setup('https://duck.ai',loaded);
 const original={animationData:{layers:[{shapes:[{ty:'tm'},{ty:'gr',it:[{ty:'tm'},{ty:'sh'}]}]}]}};
 const result=x.library.loadAnimation(original);
 assert.equal(result.animationData.layers[0].shapes.length,1);
 assert.equal(result.animationData.layers[0].shapes[0].it.length,1);
 assert.equal(original.animationData.layers[0].shapes.length,2);
 const push=x.chunks.push;vm.runInContext(script,x.context);assert.equal(push,x.chunks.push);
 assert.equal(x.library.loadAnimation({path:'animation.json'}).path,'animation.json');
}
const other=setup('https://example.org',true);assert.equal(other.window.__kurumiDuckAiCompatibility,undefined);
assert.equal(other.library.loadAnimation({animationData:{shapes:[{ty:'tm'}]}}).animationData.shapes.length,1);
console.log('PASS: loaded/lazy modules, original data, idempotence, path animation, origin isolation');
