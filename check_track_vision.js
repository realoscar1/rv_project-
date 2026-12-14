const {detectMarkers,project}=require('./track_vision.js'),assert=require("node:assert/strict");
let a=new Uint8ClampedArray(960*360*4);for(let i=100;i<120;i++)for(let j=40;j<60;j++){a[(i*960+j)*4]=200;a[(i*960+j+530)*4+1]=200}
assert.deepEqual(detectMarkers(a,960,360),[[49.5,109.5,400],[579.5,109.5,400]]);
const ref=[[50,100],[300,100],[600,100],[900,100],[950,100]];
assert.equal(project(ref,[450,100]).s,2.4);
assert.equal(project(ref,[450,300]),null);
for(let i=100;i<120;i++)for(let j=200;j<220;j++)a[(960*i+j)*4]=200;
assert.equal(detectMarkers(a,960,360)[0],null);
console.log("markers, duplicate rejection and position PASS")
