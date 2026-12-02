(async()=>{
  const fixed=__FIXED_KEY__;
  const value=fixed??(new URLSearchParams(location.search).get('__ROUTE_PARAMETER__')||'');
  const match=fixed===null?value.match(/(?:^|-)(\d+)$/):[null,0];
  if(!match)throw Error('invalid __ROUTE_KIND__ route');
  const shard=String(Number(match[1])%__SHARD_COUNT__).padStart(2,'0');
  const response=await fetch(`pages/__ROUTE_KIND__-${shard}.__JSON_SUFFIX__`);
  if(!response.ok)throw Error(`HTTP ${response.status}`);
  const page=(await __READ_JSON__)[value];
  if(!page)throw Error('__ROUTE_KIND__ route not found');
  document.open();document.write(page);document.close();
})().catch(error=>document.querySelector('main').textContent='__ERROR_PREFIX__'+error.message);
