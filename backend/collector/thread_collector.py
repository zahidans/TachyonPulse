import psutil
def get_thread_info(pid):
    try:
        process=psutil.Process(pid)
        threads=process.threads()
        thread_info=[]
        for thread in threads:
            thread_info.append({"thread_id":thread.id,
            "user_time":thread.user_time,
            "system_time":thread.system_time
            })
        return{
            "pid":process.pid,
            "threads":thread_info
        }    
    except psutil.ZombieProcess:
        return{"error":"Process is a zombia"}
    except psutil.NoSuchProcess:
        return{"error":"Process deos not exist"}
    except psutil.AccessDenied:
        return{"error":"Access denied"}
