"""Deterministic contour nesting; raster masks propose placements, vectors verify them.

Masks are search aids only. Original cutting curves are never rasterized for export.
"""
import math,random
import numpy as np
import cv2
from PIL import Image,ImageDraw
from shapely import affinity


def rotated(piece,angle):
    x0,y0,_,_=piece['bounds']
    p=affinity.translate(piece['poly'],-x0,-y0)
    a=math.radians(angle);c,s=math.cos(a),math.sin(a)
    q=affinity.affine_transform(p,[c,s,-s,c,0,0])
    rx,ry,_,_=q.bounds
    return affinity.translate(q,-rx,-ry),(rx,ry)


def orientation_masks(pieces,resolution):
    """Every allowed 15-degree orientation of each piece with its raster collision mask."""
    masks={}
    for p in pieces:
        choices=[]
        # Straight scenery and the long base gain nothing from oblique rotation.
        angles=[0,90] if max(p['bounds'][2]-p['bounds'][0],p['bounds'][3]-p['bounds'][1])>200 else range(0,360,15)
        for angle in angles:
            poly,origin=rotated(p,angle);_,_,w,h=poly.bounds
            mask=Image.new('L',(math.ceil(w/resolution)+1,math.ceil(h/resolution)+1))
            ImageDraw.Draw(mask).polygon([(x/resolution,y/resolution) for x,y in poly.exterior.coords],fill=1)
            choices.append((angle,poly,origin,w,h,np.asarray(mask,dtype=np.float32)))
        masks[p['id']]=choices
    return masks


def mark_occupied(occupied,q,resolution,gap,margin):
    """Conservative occupied envelope of a page-frame shape; exact vector distance is checked separately."""
    inflated=affinity.translate(q,-margin,-margin).buffer(gap+resolution*.8)
    ImageDraw.Draw(occupied).polygon([(a/resolution,b/resolution) for a,b in inflated.exterior.coords],fill=1)


def find_spot(choices,occupied,right,bottom,width,height,vertical,resolution,shapes,gap,margin):
    """Lowest-expansion position among the raster proposals that passes the exact gap check.

    `occupied` is the raster envelope of the usable area; `right` and `bottom` are the
    occupied box measured from the usable corner; shapes and the returned placement
    are in page coordinates.
    """
    occ=np.asarray(occupied,dtype=np.float32);ny,nx=occ.shape
    candidates=[]
    for angle,poly,origin,w,h,mask in choices:
        mh,mw=mask.shape
        if mh>ny or mw>nx:continue
        collision=cv2.matchTemplate(occ,mask,cv2.TM_CCORR)
        ys,xs=np.where(collision<.25)
        if len(xs)==0:continue
        xx=xs*resolution;yy=ys*resolution
        xr=np.maximum(right,xx+w);yb=np.maximum(bottom,yy+h)
        score=(xr*height+yb*.02 if vertical else yb*width+xr*.02)
        score+=((xx+yy)*.00001)
        top=np.argpartition(score,min(4,len(score)-1))[:5]
        for i in top:candidates.append((float(score[i]),float(xx[i]),float(yy[i]),angle,w,h,poly,origin))
    candidates.sort(key=lambda q:q[:4])
    for _,x,y,angle,w,h,poly,origin in candidates:
        q=affinity.translate(poly,x+margin,y+margin)
        if all(q.distance(other)>=gap-.00001 for other in shapes):
            return dict(x=x+margin,y=y+margin,w=w,h=h,rotation=angle,rotated_origin=origin),q
    return None,None


def sweep(order,masks,occupied,right,bottom,width,height,vertical,resolution,gap,margin,stop_on_miss,placed=None,shapes=None):
    """One bottom-left sweep in the given order; a piece without a room is skipped, or
    ends the sweep when `stop_on_miss`, and is reported in `missed`."""
    placed=[] if placed is None else placed;shapes=[] if shapes is None else shapes;missed=[]
    for p in order:
        spot,q=find_spot(masks[p['id']],occupied,right,bottom,width,height,vertical,resolution,shapes,gap,margin)
        if spot is None:
            missed.append(p)
            if stop_on_miss:break
            continue
        spot['piece']=p;placed.append(spot);shapes.append(q)
        right=max(right,spot['x']-margin+spot['w']);bottom=max(bottom,spot['y']-margin+spot['h'])
        mark_occupied(occupied,q,resolution,gap,margin)
    return placed,shapes,right,bottom,missed


def compact(placed,shapes,margin,gap):
    """Remove conservative raster padding using only exact vector distances.
    Monotone left/up moves cannot enlarge the occupied rectangle."""
    for step in [.75,.25,.05]:
        for _ in range(3):
            for axis in ['x','y']:
                for i in sorted(range(len(placed)),key=lambda i:placed[i][axis]):
                    while placed[i][axis]-step>=margin-1e-9:
                        dx,dy=(-step,0) if axis=='x' else (0,-step)
                        q=affinity.translate(shapes[i],dx,dy)
                        if any(q.distance(other)<gap+.01 for j,other in enumerate(shapes) if i!=j):break
                        placed[i][axis]-=step;shapes[i]=q


def verify_page(shapes,size,margin,gap):
    for i,p in enumerate(shapes):
        assert p.bounds[0]>=margin-1e-8 and p.bounds[1]>=margin-1e-8
        assert p.bounds[2]<=size[0]-margin+1e-8 and p.bounds[3]<=size[1]-margin+1e-8
        assert all(p.distance(q)>=gap-.00001 for q in shapes[:i])


def grid(size,margin,resolution):
    width,height=size[0]-2*margin,size[1]-2*margin
    return width,height,math.floor(width/resolution)+1,math.floor(height/resolution)+1


def shuffled(pieces,rng):
    ranks={p['id']:p['poly'].area*rng.uniform(.75,1.25) for p in pieces}
    return sorted(pieces,key=lambda p:ranks[p['id']],reverse=True)


def contour_nest(pieces,size,margin,gap,trials=48,resolution=.75):
    width,height,nx,ny=grid(size,margin,resolution)
    masks=orientation_masks(pieces,resolution)
    rng=random.Random(20261121);best=None
    for attempt in range(trials):
        vertical=attempt%2==1
        cap=width if vertical else min(width,[404,380,360,340,320,300][(attempt//2)%6])
        active_nx=math.floor(cap/resolution)+1
        placed,shapes,right,bottom,missed=sweep(shuffled(pieces,rng),masks,Image.new('L',(active_nx,ny)),0.0,0.0,
            width,height,vertical,resolution,gap,margin,True)
        if missed:continue
        area=right*bottom
        if best is None or area<best[0]:
            best=(area,placed,shapes)
            print('NEST',attempt+1,'occupied',round(right,2),round(bottom,2),'area',round(area),flush=True)
    assert best is not None,'No contour layout fits at unchanged scale and clearance'
    placed,shapes=best[1],best[2]
    compact(placed,shapes,margin,gap)
    verify_page(shapes,size,margin,gap)
    return [{'placements':placed}]


def densest_page(pieces,size,margin,gap,trials=48,resolution=.75):
    """Fill one page with as much material as bottom-left sweeps manage at unchanged
    scale and clearance; return the page and the pieces that found no room."""
    width,height,nx,ny=grid(size,margin,resolution)
    masks=orientation_masks(pieces,resolution)
    rng=random.Random(20261121);best=None
    for attempt in range(trials):
        vertical=attempt%2==1
        placed,shapes,right,bottom,missed=sweep(shuffled(pieces,rng),masks,Image.new('L',(nx,ny)),0.0,0.0,
            width,height,vertical,resolution,gap,margin,False)
        if missed:
            missed.sort(key=lambda p:p['poly'].area,reverse=True)
            # Compaction frees the raster padding along the right and bottom edges; offer it
            # to the misses once more, after a first pass that already placed some of them.
            for _ in range(2):
                compact(placed,shapes,margin,gap)
                occupied=Image.new('L',(nx,ny))
                for q in shapes:mark_occupied(occupied,q,resolution,gap,margin)
                right=max(q.bounds[2] for q in shapes)-margin;bottom=max(q.bounds[3] for q in shapes)-margin
                before=len(placed)
                placed,shapes,right,bottom,missed=sweep(missed,masks,occupied,right,bottom,width,height,vertical,
                    resolution,gap,margin,False,placed,shapes)
                if len(placed)==before:break
        material=sum(p['piece']['poly'].area for p in placed)
        if best is None or material>best[0]:
            best=(material,placed,shapes,missed)
            print('DENSE',attempt+1,'placed',len(placed),'material',round(material),'left',len(missed),flush=True)
    assert best is not None and best[1],'No piece fits on the page at unchanged scale and clearance'
    material,placed,shapes,missed=best
    compact(placed,shapes,margin,gap)
    verify_page(shapes,size,margin,gap)
    return {'placements':placed},missed
