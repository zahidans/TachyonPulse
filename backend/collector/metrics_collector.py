import psutil
import time
def get_process_metrics(pid):
    try:
        process=psutil.Process(pid)
        cpu_usage=process.cpu_percent(interval=1)
        memory_usage=process.memory_info().rss
        timestamp=time.time()
        metrics={
             "pid":process.pid,
              "cpu_usage":cpu_usage,
              "memory_usage":memory_usage,
              "timestamp":timestamp       
         }   
        return metrics
    except psutil.ZombieProcess:
        return{"error":"process is a zombie"}
    except psutil.NoSuchProcess:
        return{"error":"no such process"}
    except psutil.AccessDenied:
        return{"error":"access has been denied"}       