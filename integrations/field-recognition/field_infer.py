"""卫戍协议休整期「场上小人」识别：整帧截图 + 地图 id -> 每个有人格子的 干员/朝向/阶级/金棋/置信度。纯 CPU 可用（单帧约 40 ms）。
依赖: numpy, pillow，加 onnxruntime（.onnx 模型，推荐，免装 torch）或 torch（.pt 模型）。几何参数可传入 Harness 标定字典或独立导出的 JSON 路径。
用法:
    from field_infer import FieldRecognizer
    from harness.screen.board.field import field_geometry
    rec = FieldRecognizer('field_model.onnx', field_geometry(), threshold=0.5)   # .onnx 同目录需要 field_meta.json
    cells = rec.recognize('screenshot.png', 'm05')      # 或 'act3autochess_m05'
    # [{'row':9,'col':4,'occupied':True,'operator':'赫拉格','confidence':0.99,'dir':'RIGHT','tier':4,'gold':False,'top':[('赫拉格',0.99),...]}, ...]
operator 为 None 表示「有人但认不出」（最高概率低于 threshold，或不在词表内的新干员）。召唤物另给 summon 与 summon_id，替补干员另给 substitute 与 candidates，这两种情况 operator 也是 None。
支持 view='normal'（收起商店）与 view='shopExpanded'（商店展开，PC 直播常见）；展开视角按格距比例放大裁剪窗口，使棋子与普通视角同大小。首领战视角不处理。"""
import json,os,numpy as np
from PIL import Image
W,H,OW,OH,UP=72,128,54,96,108     # 与训练一致：脚点上方 108 px、下方 20 px、左右各 36 px，缩放到 54x96
SUMMON_OWNER={'幻影':'夜莺','工程蓄水炮':'温蒂','斯卡蒂的海嗣':'浊心斯卡蒂','全自动造型仪':'罗比菈塔','打字机':'鸿雪','铁钳号':'白铁','狼群':'伺夜','机动盾牌':'涤火杰西卡','樱桃三号':'渡桥','爬行号':'凯瑟琳','重构体':'Mon3tr','本能的召唤':'酒神','指挥中心':'可露希尔','结构性原理':'机械师'}
SUMMON_ID={'幻影':'token_10003_cgbird_bird','工程蓄水炮':'token_10009_weedy_cannon','斯卡蒂的海嗣':'token_10017_skadi2_dedant','全自动造型仪':'token_10018_robrta_mach','打字机':'token_10026_bgsnow_subbow','铁钳号':'token_10027_ironmn_pile3','狼群':'token_10028_vigil_wolf','机动盾牌':'token_10032_jesca2_jckshd','樱桃三号':'token_10037_mitm_trshrb','爬行号':'token_10041_cathy_catsld','重构体':'token_10050_monstr_prosts','本能的召唤':'token_10054_phatm2_encdool','指挥中心':'token_10066_closur_ourbase','结构性原理':'token_10069_mcnist_mcgraf'}   # 模型用的是短名，三个和游戏数据里的名字不同，按 id 对应
def _torch_net(n):
    """只在加载 .pt 时才 import torch（Win 上用 .onnx 不需要 torch）。"""
    import torch.nn as nn
    class _Net(nn.Module):
        def __init__(s,n):
            super().__init__(); L=[];c=3
            for o in (32,64,128,192):
                L+=[nn.Conv2d(c,o,3,padding=1),nn.BatchNorm2d(o),nn.ReLU(),nn.Conv2d(o,o,3,padding=1),nn.BatchNorm2d(o),nn.ReLU(),nn.MaxPool2d(2)]; c=o
            s.f=nn.Sequential(*L); s.h=nn.Sequential(nn.Flatten(),nn.Dropout(.3),nn.Linear(c*(OH//16)*(OW//16),256),nn.ReLU())
            s.cls=nn.Linear(256,n); s.dr=nn.Linear(256,4); s.tr=nn.Linear(256,12)
        def forward(s,x): z=s.h(s.f(x)); return s.cls(z),s.dr(z),s.tr(z)
    return _Net(n)
def _softmax(x): e=np.exp(x-x.max(1,keepdims=True)); return e/e.sum(1,keepdims=True)
class FieldRecognizer:
    def __init__(self,model_path,geom_path,threshold=0.5,threads=None):
        self.threshold=threshold; self._gold=None
        self.identity_review = None  # Optional verifier on the same crop, after summon and substitute checks.
        if model_path.endswith('.onnx'):
            import onnxruntime as ort
            meta=json.load(open(os.path.join(os.path.dirname(os.path.abspath(model_path)),'field_meta.json'),encoding='utf-8')); self.vocab=meta['vocab']; self.summons=set(meta.get('summons',[])); self.substitutes=meta.get('substitutes') or {}; self.dirs=meta['dirs']; self.validated=set(meta.get('validated_stages',[]))
            so=ort.SessionOptions()
            if threads: so.intra_op_num_threads=threads
            self._sess=ort.InferenceSession(model_path,so,providers=['CPUExecutionProvider']); self._fwd=self._fwd_onnx
            gold=os.path.join(os.path.dirname(os.path.abspath(model_path)),'field_gold.onnx')   # 单独的金色模型；没有这个文件就用主模型自带的金色
            self._gold=ort.InferenceSession(gold,so,providers=['CPUExecutionProvider']) if os.path.isfile(gold) else None
        else:
            import torch
            ck=torch.load(model_path,map_location='cpu',weights_only=False); self.vocab=ck['vocab']; self.summons=set(ck.get('summons',[])); self.substitutes={n:{} for n in ck.get('substitutes',[])}; self.dirs=ck['dirs']; self.validated=set(ck.get('validated_stages',[]))
            self._net=_torch_net(len(self.vocab)); self._net.load_state_dict(ck['state']); self._net.eval(); self._fwd=self._fwd_torch
            if threads: torch.set_num_threads(threads)
        g=geom_path if isinstance(geom_path,dict) else json.load(open(geom_path,encoding='utf-8'))
        self.hand=g.get('handCenters'); self.gc={tuple(map(int,k.split(','))):v for k,v in g['groundCenters'].items()}; self.stages=g['stages']; self.H={k:np.array(v['H']) for k,v in g.get('views',{}).items()}
        self.hand_views={name:v["handCenters"] for name,v in g.get("views",{}).items() if "handCenters" in v}
    def _fwd_onnx(self,X): c,d,t=self._sess.run(None,{'x':X}); return c,d,t
    def _fwd_torch(self,X):
        import torch
        with torch.no_grad(): c,d,t=self._net(torch.from_numpy(X)); return c.numpy(),d.numpy(),t.numpy()
    def _logits(self,crops):
        X=np.ascontiguousarray(np.stack(crops).transpose(0,3,1,2),dtype=np.float32)/255.0
        c,d,t=self._fwd(X); return _softmax(c),_softmax(d),_softmax(t)
    def _tiers(self,crops,pc,pt):
        """每个裁片的 (阶级, 金色, 置信度)。置信度同时管阶级和金色，取两者里较低的。"""
        k=pt.argmax(1); out=[(int(i)%6+1,bool(i//6),float(p[i])) for i,p in zip(k,pt)]
        seen=np.nonzero(pc[:,0]<.5)[0]
        if self._gold is None or not len(seen): return out
        X=np.ascontiguousarray(np.stack([crops[i] for i in seen]).transpose(0,3,1,2),dtype=np.float32)/255.0
        for i,g in zip(seen,_softmax(self._gold.run(None,{'x':X})[0])):
            t=pt[i,:6]+pt[i,6:]; out[i]=(int(t.argmax())+1,bool(g[1]>g[0]),float(min(t.max(),g.max())))
        return out
    @staticmethod
    def _stage(s): return s.split('_')[-1] if s.startswith('act3autochess_') else s
    def _proj(self,view,t):
        p=self.H[view]@np.array([t[1],t[0],1.0]); return p[0]/p[2],p[1]/p[2]
    def _anchor(self,st,t,view='normal'):
        if view=='normal' and t in self.gc: x,y=self.gc[t]
        else: x,y=self._proj(view,t)
        s=self.stages.get(st) or {}; hc=s.get('hc',{}) if view=='normal' else s.get('hcView',{}).get(view,{})
        dx,dy=hc.get(f'{t[0]},{t[1]}',(0,0)); return int(round(x+dx)),int(round(y+dy))
    def _scale(self,t,view):
        """普通视角格距 / 该视角格距，用来把棋子缩放到训练时的大小。"""
        if view=='normal': return 1.0
        a=self._proj('normal',(t[0],t[1]+1))[0]-self._proj('normal',t)[0]; b=self._proj(view,(t[0],t[1]+1))[0]-self._proj(view,t)[0]
        return a/b if b else 1.0
    @staticmethod
    def _crop(im,x,y,s=1.0):
        w,h,up=int(round(W*s)),int(round(H*s)),int(round(UP*s)); x0,y0=x-w//2,y-up
        p=np.zeros((h,w,3),np.uint8); sx0,sy0=max(0,x0),max(0,y0); sx1,sy1=min(1280,x0+w),min(720,y0+h)
        if sx1>sx0 and sy1>sy0: p[sy0-y0:sy1-y0,sx0-x0:sx1-x0]=im[sy0:sy1,sx0:sx1]
        return np.asarray(Image.fromarray(p).resize((OW,OH),Image.BILINEAR))
    def _owners_seen(self,tiles,pc):   # {格子: 模型在这格看到的名字（概率 >=0.2 就算）}，不用账本；只看确定有人的格，空格去掉空类重新归一会凭空冒出主人
        return {t:{self.vocab[1+int(k)] for k in np.nonzero(p[1:]>=.2*max(float(p[1:].sum()),1e-9))[0]} for t,p in zip(tiles,np.asarray(pc)) if p[0]<=.2}
    def _check_owner(self,row,seen):   # 主人必须在另一格看到，本格的次选不算；否则不改名，只降成“不确定”，交给点开确认
        n=row.get('summon'); here=(row.get('row'),row.get('col'))
        if n and seen is not None and not any(SUMMON_OWNER.get(n) in names for t,names in seen.items() if t!=here): row.update(summon=None,summon_id=None,confidence=min(row['confidence'],.5),owner_missing=True)
        return row
    def _name(self,n,conf):   # 召唤物单独放在 summon，operator 只会是干员
        if conf<self.threshold: return {'operator':None}
        return {'operator':None,'summon':n,'summon_id':SUMMON_ID.get(n)} if n in self.summons else {'operator':n}
    def _review_identity(self, row, crop, probabilities, tiers):
        self.identity_review(row, crop, probabilities)
        if row.get('templateIdentity'):
            # Retain the main head's joint probability for precisely the selected
            # tier and variant. The optional gold head can disagree with it.
            index = row['tier'] - 1 + 6 * int(row['gold'])
            row['templateIdentity']['variantSupport'] = float(tiers[index])

    def recognize(self,image,stage,include_empty=False,cells=None,view='normal'):
        st=self._stage(stage) if stage else None
        if st is not None and st not in self.stages: raise ValueError(f'不支持的地图 {stage}，可用: {sorted(self.stages)}')
        if st is None and cells is None: cells=[(r,c) for r in range(6,14) for c in range(-1,11) if 20<self._proj(view,(r,c))[0]<1260 and 110<self._proj(view,(r,c))[1]<600]   # 未知地图：扫整片棋盘，空格由模型的 <empty> 类过滤
        if isinstance(image,(str,bytes)) or hasattr(image,'__fspath__'): image=Image.open(image)
        if isinstance(image,Image.Image): image=np.asarray(image.convert('RGB').resize((1280,720)))
        elif image.shape[:2]!=(720,1280): image=np.asarray(Image.fromarray(image).resize((1280,720)))
        tiles=[tuple(t) for t in (cells or self.stages[st]['tiles']) if view!='normal' or tuple(t) in self.gc]
        crops=[self._crop(image,*self._anchor(st,t,view),self._scale(t,view)) for t in tiles]; pc,pd,pt=self._logits(crops); tiers=self._tiers(crops,pc,pt); seen=None
        if self.summons and any(int(np.argmax(p))>0 and self.vocab[int(np.argmax(p))] in self.summons for p in pc):   # 认出召唤物才整盘找一遍主人
            al=[tuple(t) for t in self.stages[st]['tiles'] if view!='normal' or tuple(t) in self.gc] if st else tiles
            seen=self._owners_seen(tiles,pc) if set(al)<=set(tiles) else self._owners_seen(al,self._logits([self._crop(image,*self._anchor(st,t,view),self._scale(t,view)) for t in al])[0]); self.last_seen=seen
        out=[]
        for i,(r,col) in enumerate(tiles):
            pe=float(pc[i,0]); occ=pe<0.5
            if not occ and not include_empty: continue
            row={'row':r,'col':col,'occupied':occ,'p_empty':round(pe,4)}
            if occ:
                p=pc[i,1:]; k=int(p.argmax()); conf=float(p[k]/p.sum()); top=[(self.vocab[1+int(j)],round(float(p[j]/p.sum()),4)) for j in np.argsort(-p)[:3]]
                row.update(**self._name(self.vocab[1+k],conf),confidence=round(conf,4),top=top,
                    dir=self.dirs[int(pd[i].argmax())],dir_confidence=round(float(pd[i].max()),4),tier=tiers[i][0],gold=tiers[i][1],tier_confidence=round(tiers[i][2],4))
            row = self._check_substitute(self._check_owner(row,seen))
            if occ and self.identity_review is not None:
                self._review_identity(row, crops[i], pc[i, 1:], pt[i])
            out.append(row)
        return out
    def recognize_bench(self,image,include_empty=False,view="normal"):
        """整备区 10 个槽位（从左到右，槽位 i 对应日志里的 hand[i]）。"""
        if self.hand is None: raise ValueError('标定缺少整备区坐标 handCenters')
        if isinstance(image,(str,bytes)) or hasattr(image,'__fspath__'): image=Image.open(image)
        if isinstance(image,Image.Image): image=np.asarray(image.convert('RGB').resize((1280,720)))
        elif image.shape[:2]!=(720,1280): image=np.asarray(Image.fromarray(image).resize((1280,720)))
        centers=self.hand if view=="normal" else self.hand_views.get(view)
        if not centers or len(centers)!=len(self.hand): raise ValueError(f"Unsupported bench view: {view}")
        crops=[self._crop(image,int(x),int(y)+4) for x,y in centers]; pc,_,pt=self._logits(crops); tiers=self._tiers(crops,pc,pt)
        out=[]
        for i in range(len(self.hand)):
            pe=float(pc[i,0]); occ=pe<0.5
            if not occ and not include_empty: continue
            row={'slot':i,'occupied':occ,'p_empty':round(pe,4)}
            if occ:
                p=pc[i,1:]; k=int(p.argmax()); conf=float(p[k]/p.sum()); row.update(**self._name(self.vocab[1+k],conf),confidence=round(conf,4),top=[(self.vocab[1+int(j)],round(float(p[j]/p.sum()),4)) for j in np.argsort(-p)[:3]],tier=tiers[i][0],gold=tiers[i][1],tier_confidence=round(tiers[i][2],4))
            row = self._check_substitute(row)
            if occ and self.identity_review is not None:
                self._review_identity(row, crops[i], pc[i, 1:], pt[i])
            out.append(row)
        return out
    def _check_substitute(self,row):
        """替补干员（玩家没有原干员时出场）：名字放在 substitute，operator 置空；candidates 是 {阶级: [可能的棋子]}，要靠账本或盟约确定是哪枚。"""
        n=row.get('operator')
        if n in self.substitutes: row.update(operator=None,substitute=n,candidates=self.substitutes[n])
        return row
    def is_validated(self,stage): return self._stage(stage) in self.validated
