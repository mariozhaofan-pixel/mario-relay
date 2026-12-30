"""Reuse recognition for identical line crops of the previous window frame."""
from __future__ import annotations

from copy import copy
import hashlib

import numpy as np


class _CachedTextRecognizer:
    def __init__(self, recognizer, owner):
        self._recognizer=copy(recognizer)
        self._owner=owner

    def __call__(self, img_list, return_word_box=False):
        rec=self._recognizer
        if return_word_box:
            return rec(img_list,return_word_box)
        images=[img_list] if isinstance(img_list,np.ndarray) else img_list
        previous=self._owner.line_cache
        current={}
        result=[None]*len(images)
        elapsed=0.
        widths=[img.shape[1]/img.shape[0] for img in images]
        indices=np.argsort(widths)
        _,height,width=rec.rec_image_shape
        for at in range(0,len(images),rec.rec_batch_num):
            batch=indices[at:at+rec.rec_batch_num]
            widest=batch[-1]
            ratio=max(width/height,widths[widest])
            missing=[]
            keys={}
            for i in batch:
                crop=np.ascontiguousarray(images[i])
                key=(crop.shape,crop.dtype.str,ratio,hashlib.blake2s(crop,digest_size=16).digest())
                if key in previous:
                    result[i]=current[key]=previous[key]
                else:
                    keys[i]=key
                    missing.append(i)
            if not missing:
                continue
            # RapidOCR pads the whole batch to its widest line. Preserve that
            # width even when the longest line is already present in the cache.
            run=list(missing)
            if widths[widest]>width/height and widest not in missing:
                run.append(widest)
            values,seconds=rec([images[i] for i in run],False)
            elapsed+=seconds
            for pos,i in enumerate(missing):
                value=result[i]=values[pos]
                if value[0] and np.isfinite(value[1]):
                    current[keys[i]]=value
        self._owner.line_cache=current
        return result,elapsed


def cached_reader(ocr, owner):
    if owner is None or not isinstance(getattr(owner,"line_cache",None),dict):
        return ocr
    from rapidocr_onnxruntime import RapidOCR
    if not isinstance(ocr,RapidOCR):
        return ocr
    reader=copy(ocr)
    reader.text_det=copy(ocr.text_det)
    reader.text_det.postprocess_op=copy(ocr.text_det.postprocess_op)
    reader.text_rec=_CachedTextRecognizer(ocr.text_rec,owner)
    return reader
