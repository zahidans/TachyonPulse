import psutil
import time


def get_process_info(pid):
    try:
        process = psutil.Process(pid)
        process_info={
            "pid":process.pid,
            "name":process.name(),
            "status":process.status(),
            "start_time":time.strftime("%Y-%m-%d %H:%M:%S",
                                       time.localtime(process.create_time())
            ),
            "cmdline":process.cmdline()
        }
        return process_info
    except psutil.ZombieProcess:
            return{"error":"Process is a zombie"}   
    except psutil.NoSuchProcess:
        return{"error":"Process does not exist"}
    except psutil.AccessDenied:
        return{"error":"Access denied"}
    
      




        