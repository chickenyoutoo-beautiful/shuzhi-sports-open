import os
import shutil
import zipfile

here = os.path.dirname(os.path.abspath(__file__))
out = os.path.join(here, 'out')
shutil.copy(os.path.join(out, 'base.apk'), os.path.join(out, 'unsigned.apk'))
with zipfile.ZipFile(os.path.join(out, 'unsigned.apk'), 'a', zipfile.ZIP_DEFLATED) as z:
    z.write(os.path.join(out, 'classes.dex'), 'classes.dex')
print('dex added')
