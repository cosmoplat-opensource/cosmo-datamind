/* ECharts 图表的创建和坐标轴样式。 */
function mk(el,opt){const old=echarts.getInstanceByDom(el);if(old)old.dispose();const c=echarts.init(el,null,{renderer:'canvas'});c.setOption(opt);
 if(!mk._resizeHooked){mk._resizeHooked=true;addEventListener('resize',()=>{document.querySelectorAll('.chart,[_echarts_instance_]').forEach(d=>{const i=echarts.getInstanceByDom(d);if(i)i.resize();})});}
 return c}
const AX={axisLine:{lineStyle:{color:'#dbe4fb'}},axisLabel:{color:'#64748b'},splitLine:{lineStyle:{color:'#eef2ff'}}};
