import os


def prepare(workspace, metadata):
    path = os.path.join(workspace, "preserve.py")
    with open(path, "wb") as handle:
        handle.write(b'VALUE = 1\r\nLABEL = "stay"\r\n')
    os.chmod(path, 0o751)
