import sys
import os
import traceback
def get_stack_info():
    try:
        frames=sys._current_frames()
        stack_info=[]
        for thread_id,frame in frames.items():
            stack_trace=traceback.extract_stack(frame)
            thread_stack=[]
            for item in stack_trace:
                thread_stack.append({
                    "function":item.name,
                    "filename":item.filename,
                    "line_number":item.lineno
                })
            stack_info.append({
                "thread_id":thread_id,
                "stack":thread_stack
            })
        return{
            "pid":os.getpid(),
            "threads":stack_info
        }  
    except Exception as error:
        return{"error":str(error)}         