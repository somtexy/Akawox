// AkawoX v10 fast loading: splash shows once per browser session for at most
// ~350ms, then never blocks navigation again. Progress bar is snappy, page
// reveal is instant, count-up finishes in 700ms. Logo/piggy animation speed
// is unchanged (CSS bob 3.5s / breathe 2.2s — visible, not shaking).
(function(){
  var splash=document.getElementById('splash'),bar=document.getElementById('progress');
  var seen=false;
  try{ seen=sessionStorage.getItem('akawox-splash')==='1'; sessionStorage.setItem('akawox-splash','1'); }catch(e){}
  function done(){ if(splash) splash.classList.add('done');
    if(bar){ bar.style.width='100%'; setTimeout(function(){bar.style.opacity='0'},150); } }
  if(seen){ if(splash) splash.classList.add('done'); if(bar) bar.style.opacity='0'; }
  else{
    if(bar) bar.style.width='72%';
    // Hide as soon as the page is parsed, and never hold longer than 350ms.
    if(document.readyState!=='loading') setTimeout(done,120);
    else document.addEventListener('DOMContentLoaded',function(){ setTimeout(done,120); });
    setTimeout(done,350); // hard cap — splash can never trap the user
  }
  document.addEventListener('click',function(e){
    var a=e.target.closest('a[href]'); if(!a) return;
    var href=a.getAttribute('href');
    // Progress bar only on navigation — the splash never comes back.
    if(href && href[0]!=='#' && !a.target && bar){ bar.style.opacity='1'; bar.style.width='82%'; }
  });
  // Prefetch same-site pages on hover/touch so the tap feels instant.
  var prefetched={};
  function prefetch(a){
    var href=a&&a.getAttribute('href');
    if(!href||href[0]==='#'||a.target||prefetched[href]) return;
    if(href.indexOf('http')===0 && href.indexOf(location.origin)!==0) return;
    if(/logout|statement|\.csv/.test(href)) return;
    prefetched[href]=1;
    var l=document.createElement('link'); l.rel='prefetch'; l.href=href; document.head.appendChild(l);
  }
  document.addEventListener('mouseover',function(e){ prefetch(e.target.closest('a[href]')); },{passive:true});
  document.addEventListener('touchstart',function(e){ prefetch(e.target.closest('a[href]')); },{passive:true});
  document.querySelectorAll('form').forEach(function(f){
    f.addEventListener('submit',function(){
      var b=f.querySelector('button[type=submit],button:not([type])');
      if(b){ b.classList.add('loading'); b.disabled=true; }
      if(bar){ bar.style.opacity='1'; bar.style.width='86%'; }
    });
  });
  // count-up stats (700ms — quick, still visible)
  document.querySelectorAll('[data-count]').forEach(function(el){
    var target=parseFloat(el.dataset.count||'0'),start=null;
    function step(ts){ if(!start)start=ts; var p=Math.min((ts-start)/700,1);
      var v=target*(1-Math.pow(1-p,3));
      el.textContent='\u20a6'+v.toLocaleString('en-NG',{maximumFractionDigits:0});
      if(p<1) requestAnimationFrame(step); }
    requestAnimationFrame(step);
  });
  // copy invite code
  document.querySelectorAll('[data-copy]').forEach(function(el){
    el.addEventListener('click',function(){
      if(navigator.clipboard) navigator.clipboard.writeText(el.dataset.copy);
      el.textContent='Copied'; setTimeout(function(){el.textContent='Copy code';},1600);
    });
  });
  var burger=document.getElementById('burger'),drawer=document.getElementById('drawer'),scrim=document.getElementById('scrim');
  function toggle(o){ if(drawer)drawer.classList.toggle('open',o); if(scrim)scrim.classList.toggle('open',o); }
  if(burger)burger.addEventListener('click',function(){toggle(true)});
  if(scrim)scrim.addEventListener('click',function(){toggle(false)});
})();
