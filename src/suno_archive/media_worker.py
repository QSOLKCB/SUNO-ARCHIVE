"""Exec-only decoder worker: limits applied before invoking local FFmpeg tools."""
import os
import resource
import sys

def main():
    seconds=int(sys.argv[1])
    resource.setrlimit(resource.RLIMIT_AS,(2*1024**3,2*1024**3))
    resource.setrlimit(resource.RLIMIT_CPU,(seconds,seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE,(1024*1024,1024*1024))
    resource.setrlimit(resource.RLIMIT_NOFILE,(128,128))
    resource.setrlimit(resource.RLIMIT_CORE,(0,0))
    os.execv(sys.argv[2],sys.argv[2:])

if __name__=="__main__": main()
