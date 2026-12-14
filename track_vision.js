'use strict';
// Connected components in saturated red and green. Ambiguous detections are rejected.
function detectMarkers(p,w,h){
 const mask=new Uint8Array(w*h),fifo=new Int32Array(w*h),out=[[],[]];
 for(let i=0;i<mask.length;i++){
  const r=p[i*4],g=p[i*4+1],b=p[i*4+2];
  mask[i]=r>95&&r>1.55*g&&r>1.5*b?1:g>80&&g>1.45*r&&g>1.35*b?2:0
 }
 for(let i=0;i<mask.length;i++){
  const k=mask[i];if(!k)continue;
  let n=1,j=0,x=0,y=0,l=w,t=h,r=0,b=0;fifo[0]=i;mask[i]=0;
  while(j<n){
   const a=fifo[j++],u=a%w,v=Math.floor(a/w);x+=u;y+=v;l=Math.min(l,u);r=Math.max(r,u);t=Math.min(t,v);b=Math.max(b,v);
   for(const z of [a-1,a+1,a-w,a+w]){
    if(mask[z]===k&&Math.abs(z%w-u)<=1){mask[z]=0;fifo[n++]=z}
   }
  }
  const dx=r-l+1,dy=b-t+1;
  if(n>=24&&n<w*h*.025&&dx/dy>.45&&dx/dy<2.2&&n/(dx*dy)>.48)out[k-1].push([x/n,y/n,n])
 }
 return out.map(a=>a.length===1?a[0]:null)
}
function project(marks,pt){
 if(!pt||marks.length!==5)return null;
 const [x0,y0]=marks[0],dx=marks[4][0]-x0,dy=marks[4][1]-y0,L=Math.hypot(dx,dy);
 if(L<250)return null;
 const u=p=>((p[0]-x0)*dx+(p[1]-y0)*dy)/L;
 const v=p=>((p[1]-y0)*dx-(p[0]-x0)*dy)/L;
 const points=marks.map(u),dist=[0,1.5,3.3,5.1,5.4];
 if(points.some((x,i)=>i&&x-points[i-1]<10)||marks.some(p=>Math.abs(v(p))>L*.025))return null;
 const x=u(pt);let i=0;while(i<3&&x>points[i+1])i++;
 const a=(x-points[i])/(points[i+1]-points[i]);
 const s=dist[i]+a*(dist[i+1]-dist[i]),offset=(v(pt)-v(marks[i])*(1-a)-v(marks[i+1])*a)*5.4/L;
 return s>=-.1&&s<=5.5&&Math.abs(offset)<=.30?{s,offset}:null
}
if(typeof module!=='undefined')module.exports={detectMarkers,project};
