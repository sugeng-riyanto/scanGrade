(() => {
  const FRAMES = 14;
  const MIME = new Set(['image/png','image/jpeg','image/webp','video/mp4','video/webm']);
  const COLORS = {sage:'#91a995',navy:'#223450',violet:'#5a4275'};
  const STUDIOS = {
    daylight: ['#f4ecdc', '#d7e6e3', '#b7cac7'],
    midnight: ['#14253b', '#263a59', '#52678a'],
  };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const alpha = (r,g,b) => g < 75 ? 255 : Math.round(255 * (1 - clamp((g - Math.max(r,b) - 20) / 45, 0, 1)));
  const deadline = (promise, ms = 5000) => new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error('Timed out')), ms);
    Promise.resolve(promise).then(value => { clearTimeout(t); resolve(value); },
      error => { clearTimeout(t); reject(error); });
  });
  const canvas = () => document.createElement('canvas');
  function cover(ctx, target, x, y, w, h) {
    const sw = target.videoWidth || target.naturalWidth || target.width;
    const sh = target.videoHeight || target.naturalHeight || target.height;
    if (!sw || !sh) return;
    const ratio = Math.max(w / sw, h / sh);
    ctx.drawImage(target, x + (w - sw * ratio) / 2, y + (h - sh * ratio) / 2, sw * ratio, sh * ratio);
  }
  function studio(ctx, w, h, palette) {
    const gradient = ctx.createLinearGradient(0, h, w, 0);
    gradient.addColorStop(0, palette[0]);
    gradient.addColorStop(1, palette[1]);
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, w, h);
    // An understated frame at the sides leaves a clean center behind faces.
    ctx.strokeStyle = palette[2];
    ctx.lineWidth = Math.max(1, w * .003);
    ctx.strokeRect(w * .05, h * .10, w * .19, h * .8);
    ctx.strokeRect(w * .76, h * .10, w * .19, h * .8);
  }
  function picture(ctx,w,h, mode, ms) {
    const palette = mode === 'cozy' ? ['#75564d','#b89170','#e6c6a3'] : ['#203651','#4d6888','#abc1d8'];
    const sky = ctx.createLinearGradient(0,0,w,h);
    sky.addColorStop(0,palette[0]); sky.addColorStop(1,palette[1]);
    ctx.fillStyle=sky; ctx.fillRect(0,0,w,h);
    if (mode === 'motion') {
      const u=(Math.sin(ms/4300)+1)*.5, v=(Math.cos(ms/5000)+1)*.5;
      const halo=ctx.createRadialGradient(w*u,h*v,0,w*u,h*v,w*.8);
      halo.addColorStop(0,'#afc4ff'); halo.addColorStop(1,'#29375300');
      ctx.fillStyle=halo;ctx.fillRect(0,0,w,h); return;
    }
    ctx.fillStyle=palette[2];
    ctx.fillRect(w*.05,h*.10,w*.26,h*.57);
    ctx.fillStyle=palette[1];
    ctx.fillRect(w*.061,h*.12,w*.238,h*.52);
    ctx.strokeStyle=palette[2];ctx.lineWidth=w*.006;
    ctx.beginPath();ctx.moveTo(w*.18,h*.12);ctx.lineTo(w*.18,h*.64);
    ctx.moveTo(w*.06,h*.36);ctx.lineTo(w*.3,h*.36);ctx.stroke();
    ctx.fillStyle=palette[0];ctx.fillRect(0,h*.82,w,h*.18);
    if(mode==='cozy') {
      ctx.fillStyle='#e8be8b';ctx.beginPath();ctx.ellipse(w*.83,h*.37,w*.10,h*.10,0,0,Math.PI*2);ctx.fill();
      ctx.fillStyle='#7c5b52';ctx.fillRect(w*.827,h*.43,w*.006,h*.36);
    } else {
      ctx.fillStyle='#a7b8ca';ctx.fillRect(w*.72,h*.24,w*.20,h*.34);
      ctx.fillStyle='#49617c';ctx.fillRect(w*.733,h*.26,w*.175,h*.30);
      ctx.fillStyle='#8ca9aa';ctx.fillRect(w*.83,h*.66,w*.04,h*.14);
    }
  }
  function playback(element) {
    return deadline(element.play()).then(() => {
      if (element.readyState >= 2) return;
      return deadline(new Promise((resolve, reject) => {
        element.addEventListener('loadeddata',resolve,{once:true});
        element.addEventListener('error',reject,{once:true});
      }));
    });
  }
  function segmenterPromise(data) {
    for (const key of ['vision','wasm','model']) {
      if (!data[key] || new URL(data[key],location.href).origin !== location.origin) throw Error('Invalid assets');
    }
    // No external runtime fetch, user file, or pixel upload.
    return import(new URL(data.vision,location.href).href)
      .then(async ({FilesetResolver,ImageSegmenter}) => {
        const fileSet=await FilesetResolver.forVisionTasks(data.wasm);
        return ImageSegmenter.createFromOptions(fileSet,{
          baseOptions:{modelAssetPath:data.model,delegate:'CPU'},
          runningMode:'VIDEO',outputCategoryMask:false,outputConfidenceMasks:true,
        });
      });
  }

  class CameraProcessor {
    constructor(choice, assets, failure) {
      this.name='ScanMeet camera background';
      this.choice=choice;
      this.assets=assets;
      this.failure=failure;
      this.epoch=0;
    }
    async init(opts) {
      const epoch=++this.epoch;
      const current=() => epoch === this.epoch;
      try {
        const raw=this.raw=document.createElement('video');
        raw.muted=true;raw.playsInline=true;
        raw.srcObject=new MediaStream([opts.track]);
        await playback(raw);
        if(!current()) return;
        if (this.choice.file && this.choice.mode === 'file') {
          const file=this.choice.file;
          const bg=this.backdrop=file.type.startsWith('video/')
            ? document.createElement('video') : new Image();
          this.blob=URL.createObjectURL(file);
          if(file.type.startsWith('video/')) {
            bg.muted=true; bg.defaultMuted=true; bg.loop=true;bg.playsInline=true;
            bg.src=this.blob;
            await playback(bg);
            if (bg.videoWidth*bg.videoHeight > 1920*1080 || !Number.isFinite(bg.duration) || bg.duration>30) throw Error('video_limits');
          } else {
            bg.src=this.blob;
            await deadline(bg.decode());
            if (bg.naturalWidth*bg.naturalHeight>8e6)throw Error('image_limits');
          }
        }
        if(!current()) return;
        if (this.choice.mode !== 'off' && !this.choice.green) {
          const pending=segmenterPromise(this.assets);
          // A late initialization after cancellation must not keep its WASM state.
          pending.then(s => { if (!current()) s.close(); }, () => {});
          const segmenter=await deadline(pending, 15000);
          if(!current()) return;
          this.segmenter=segmenter;
        }
        this.output=canvas(); this.foreground=canvas(); this.matte=canvas();
        const factor=Math.min(1,640/raw.videoWidth,640/raw.videoHeight);
        const w=Math.max(1,Math.round(raw.videoWidth*factor)), h=Math.max(1,Math.round(raw.videoHeight*factor));
        this.output.width=this.foreground.width=w;
        this.output.height=this.foreground.height=h;
        this.bgCtx=this.output.getContext('2d',{alpha:false});
        this.fgCtx=this.foreground.getContext('2d',{willReadFrequently:this.choice.green});
        this.maskCtx=this.matte.getContext('2d');
        if (!this.bgCtx || !this.fgCtx || !this.maskCtx || typeof this.output.captureStream!=='function') throw Error('unsupported');
        if(this.choice.mode==='blur' && !('filter' in this.bgCtx)) throw Error('unsupported');
        this.frame(performance.now());
        this.processedTrack=this.output.captureStream(FRAMES).getVideoTracks()[0];
        if(!this.processedTrack) throw Error('unsupported');
        let last=performance.now();
        const tick=() => {
          if(!current()) return;
          try {
            const now=performance.now();
            if(this.raw.readyState>=2 && now-last >= 1000/FRAMES-4) {
              this.frame(now);
              last=now;
            }
            this.timer=setTimeout(tick,1000/FRAMES);
          } catch {
            // Do not revert to a raw camera in a live room on effect failure.
            this.bgCtx.fillStyle='#13213c';
            this.bgCtx.fillRect(0,0,this.output.width,this.output.height);
            this.failure?.();
          }
        };
        this.timer=setTimeout(tick,1000/FRAMES);
      } catch(e) {
        if(current()) await this.destroy();
        throw e;
      }
    }
    frame(ms) {
      const w=this.output.width,h=this.output.height;
      const ctx=this.bgCtx, fg=this.fgCtx, maskCtx=this.maskCtx;
      const mode=this.choice.mode;
      if(mode==='off') {ctx.drawImage(this.raw,0,0,w,h);return;}
      fg.clearRect(0,0,w,h);
      fg.drawImage(this.raw,0,0,w,h);
      if(this.choice.green) {
        const frame=fg.getImageData(0,0,w,h);
        for(let i=0;i<frame.data.length;i+=4) {
          frame.data[i+3]=alpha(frame.data[i],frame.data[i+1],frame.data[i+2]);
        }
        fg.putImageData(frame,0,0);
      } else {
        this.segmenter.segmentForVideo(this.raw,ms, result => {
          const masks=result.confidenceMasks;
          // The pinned landscape model emits one foreground mask. A
          // two-class Tasks model emits background then foreground.
          const mask=masks?.length===1?masks[0]:masks?.[1];
          if(!mask) throw Error('Missing person mask');
          if(this.matte.width!==mask.width || this.matte.height!==mask.height) {
            this.matte.width=mask.width;this.matte.height=mask.height;
          }
          const confidence=mask.getAsFloat32Array();
          const pixels=maskCtx.createImageData(mask.width,mask.height);
          for(let j=0;j<confidence.length;j++) pixels.data[j*4+3]=Math.round(clamp((confidence[j]-.40)/.32,0,1)*255);
          maskCtx.putImageData(pixels,0,0);
          fg.globalCompositeOperation='destination-in';
          fg.drawImage(this.matte,0,0,w,h);
          fg.globalCompositeOperation='source-over';
        });
      }
      ctx.fillStyle=COLORS[mode] || '#30425a';
      ctx.fillRect(0,0,w,h);
      if(mode==='blur') {
        ctx.save();
        ctx.filter='blur(16px)';
        cover(ctx,this.raw,-14,-14,w+28,h+28);
        ctx.restore();
      } else if(this.backdrop) cover(ctx,this.backdrop,0,0,w,h);
      else if (Object.prototype.hasOwnProperty.call(STUDIOS, mode)) studio(ctx, w, h, STUDIOS[mode]);
      else if(['office','cozy','motion'].includes(mode)) picture(ctx,w,h,mode,ms);
      ctx.drawImage(this.foreground,0,0);
    }
    async destroy() {
      this.epoch++;
      clearTimeout(this.timer);
      this.processedTrack?.stop();
      this.processedTrack=undefined;
      this.segmenter?.close();
      this.segmenter=undefined;
      if(this.raw) {this.raw.pause();this.raw.srcObject=null;this.raw=undefined;}
      if(this.backdrop) {this.backdrop.pause?.();this.backdrop.removeAttribute('src');this.backdrop.load?.();this.backdrop=undefined;}
      if(this.blob) {URL.revokeObjectURL(this.blob);this.blob=undefined;}
    }
    async restart(opts) {await this.destroy(); await this.init(opts);}
  }

  function install(root) {
    const pane=root.querySelector('[data-sm-background]');
    if(!pane)return null;
    const find=(name)=>pane.querySelector('[data-bg-'+name+']');
    const toggle=root.querySelector('[data-sm-bg-toggle]');
    const local=(a,b)=>(document.documentElement.lang||'id').startsWith('en')?b:a;
    const say=(a,b)=>{find('status').textContent=local(a,b);};
    const blocked=[find('selection'),find('green'),find('file'),find('preview'),find('reset')];
    let preview, previewRaw, generation=0, inUse=false, busy=false;
    const show=()=>{
      blocked.forEach(item=>{item.disabled=inUse||busy;});
      if(['off','blur'].includes(find('selection').value))find('green').disabled=true;
    };
    const stopPreview=()=>{
      generation++;
      preview?.destroy();preview=undefined;
      previewRaw?.stop();previewRaw=undefined;
      const media=find('preview-video');
      media.srcObject=null;media.hidden=true;find('stop').hidden=true;
    };
    const choice=()=>{
      const mode=find('selection').value;
      const file=mode==='file'?find('file').files[0]:null;
      if(mode==='file'&&(!file||!MIME.has(file.type)||file.size===0||file.size>20_000_000))throw Error('file_limits');
      return {mode,file,green:mode!=='off'&&mode!=='blur'&&find('green').checked};
    };
    const failed=()=>say('Efek berhenti. Kamera tidak kembali otomatis ke gambar asli.',
      'The effect stopped. The camera does not automatically return to the original image.');
    const issue=(e)=>{
      if(['file_limits','image_limits','video_limits'].includes(e.message)) {
        say('Pilih gambar atau video yang didukung. Video maksimal 30 detik dan 1080p.',
          'Choose a supported image or video. Video is limited to 30 seconds and 1080p.');
      } else say('Latar tidak tersedia. Pilih kamera normal untuk melanjutkan.',
        'This background is unavailable. Choose the original camera to continue.');
    };
    toggle?.addEventListener('click',()=>{pane.open=!pane.open;if(pane.open)pane.querySelector('summary').focus();});
    pane.addEventListener('toggle',()=>{toggle?.setAttribute('aria-expanded',String(pane.open));if(!pane.open)stopPreview();});
    find('selection').addEventListener('change',()=>{
      stopPreview();
      const mode=find('selection').value;
      find('file-label').hidden=mode!=='file';
      if(mode!=='file')find('file').value='';
      if (mode==='off' || mode==='blur') find('green').checked=false;
      show();
    });
    find('file').addEventListener('change',stopPreview);
    find('green').addEventListener('change',stopPreview);
    find('reset').addEventListener('click',()=>{
      stopPreview();find('selection').value='off';find('green').checked=false;
      find('file-label').hidden=true;find('file').value='';show();
      say('Kamera normal dipilih.','Original camera selected.');
    });
    find('stop').addEventListener('click',()=>{stopPreview();say('Pratinjau berhenti.','Preview stopped.');});
    find('preview').addEventListener('click',async()=>{
      if(inUse||busy)return;
      stopPreview();const requestId=generation;
      busy=true;show();
      say('Menyiapkan pratinjau…','Preparing preview…');
      find('stop').hidden=false;
      try {
        const candidate=choice();
        const media=await navigator.mediaDevices.getUserMedia({video:{width:{ideal:640},height:{ideal:360},frameRate:{ideal:15}},audio:false});
        const track=media.getVideoTracks()[0];
        if(requestId!==generation||document.hidden) {track?.stop();return;}
        if(!track)throw Error('unsupported');
        previewRaw=track;
        const instance=new CameraProcessor(candidate,pane.dataset,failed);
        preview=instance;
        await instance.init({track});
        if(requestId!==generation||document.hidden)return;
        const element=find('preview-video');
        element.srcObject=new MediaStream([instance.processedTrack]);
        element.hidden=false;
        await element.play();
        if(requestId===generation)say('Pratinjau privat. Efek ini dipakai saat kamera dinyalakan.',
          'Private preview. This setting applies when you turn your camera on.');
      } catch(e) {if(requestId===generation){stopPreview();issue(e);}}
      finally {busy=false;show();}
    });
    document.addEventListener('visibilitychange',()=>{if(document.hidden)stopPreview();});
    window.addEventListener('pagehide',stopPreview);
    window.addEventListener('scanmeet:release-preview',stopPreview);
    show();
    return {
      stopPreview,
      setInUse(value){inUse=Boolean(value);show();},
      setBusy(value){busy=Boolean(value);show();},
      processor(){const settings=choice();return settings.mode==='off'?null:new CameraProcessor(settings,pane.dataset,failed);},
      issue,
    };
  }
  window.ScanMeetBackground={install, CameraProcessor, greenAlpha:alpha};
})();
