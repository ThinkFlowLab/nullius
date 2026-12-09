# The upstream's sandbox (docker/sandbox.Dockerfile at the tested commit) on Nullius's base image:
# the same system libraries and Python packages, so a program that runs here runs the same at scoring.
# Plus libosmesa6, which the upstream's headless sandbox (docker/sandbox.arm64.Dockerfile) adds: with no display
# or GPU, VTK draws through OSMesa, and without it the renderer in tools.py segfaults.
# Its pillow and vtk are unpinned there; here they are the upstream's uv.lock pins, the ones its renderer
# drew the targets with. Its sitecustomize.py (the CadQuery 2.3 / OCP 7.9 HashCode patch) is fetched
# from the tested commit and checked, not copied. It takes the place of Ubuntu's own sitecustomize.py, which
# comes first on the path and would hide it; the upstream's python:3.12-slim image has none.
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        libosmesa6 libgl1 libglx-mesa0 libxrender1 libxext6 libsm6 \
 && rm -rf /var/lib/apt/lists/*
RUN uv pip install --system --break-system-packages --no-cache \
        cadquery==2.3.0 cadquery-ocp==7.9.3.0 \
        numpy==1.26.4 scipy==1.17.1 trimesh==4.12.2 \
        multimethod==2.0.2 typish==1.9.3 nptyping==2.5.0 ezdxf==1.4.3 \
        nlopt==2.7.1 casadi==3.7.2 pillow==12.2.0 vtk==9.5.2
RUN rm -f /usr/lib/python3.12/sitecustomize.py \
 && curl -fsSLo /usr/lib/python3.12/sitecustomize.py \
        https://raw.githubusercontent.com/BenchCAD/BenchCAD-main/77fd16a80a4e5fc39964ee23b6cc3225beefac8f/docker/sitecustomize.py \
 && echo "3feeffecbbd61e41d31d1d199c2d35a6995d54acc289128cdaaa153fce2e41c2  /usr/lib/python3.12/sitecustomize.py" | sha256sum -c - \
 && python3 -c "import cadquery as cq, vtk, PIL; cq.Workplane().box(1, 1, 1).edges().fillet(0.1)" \
 && python3 -c "import vtk; w = vtk.vtkRenderWindow(); w.SetOffScreenRendering(1); w.Render()"
