from pathlib import Path,PurePosixPath
import zipfile
def safe_extract_zip(path:Path,destination:Path,*,max_bytes=500_000_000,max_files=5000,max_depth=8):
    dest=destination.resolve();dest.mkdir(parents=True,exist_ok=True);total=0;out=[]
    with zipfile.ZipFile(path) as z:
        infos=z.infolist()
        if len(infos)>max_files: raise ValueError('archive file-count limit exceeded')
        for info in infos:
            name=PurePosixPath(info.filename)
            if name.is_absolute() or '..' in name.parts or len(name.parts)>max_depth or '\\' in info.filename or info.filename.startswith(('/','\\')): raise ValueError(f'unsafe archive path: {info.filename}')
            if (info.external_attr>>16)&0o170000==0o120000: raise ValueError('archive symlinks are not allowed')
            total+=info.file_size
            if total>max_bytes: raise ValueError('archive expanded-size limit exceeded')
            target=(dest/Path(*name.parts)).resolve()
            if dest not in target.parents and target!=dest: raise ValueError('archive path escapes destination')
            if info.is_dir(): target.mkdir(parents=True,exist_ok=True);continue
            target.parent.mkdir(parents=True,exist_ok=True)
            with z.open(info) as src,target.open('wb') as dst:
                copied=0
                while chunk:=src.read(1024*1024):
                    copied+=len(chunk)
                    if copied>info.file_size or copied>max_bytes: raise ValueError('archive entry exceeded declared size')
                    dst.write(chunk)
            out.append(target)
    return out
