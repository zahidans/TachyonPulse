import os
from backend.profiler.sampler import run_sampler
def aggregate_records(snapshots):
    aggregated={}
    for snapshot in snapshots:
        for record in snapshot["records"]:
             function_name=record["function"]
             if function_name in aggregated:
               aggregated[function_name]["count"]+=1
               #aggregated[function_name]["total_time"]+=record["time"]
             else:
                  aggregated[function_name] ={
                        "count":1,
                  }        
    return aggregated
if __name__=="__main__":
        pid=os.getpid()
        snapshots=run_sampler(pid,interval=2,total_samples=3)
        result=aggregate_records(snapshots)
        print("Aggregated Records:",result)
               
                                        
        
    