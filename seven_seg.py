import random
SEQ=[]
def carregar_config(p): return {"tamanho":[320,398],"cantos":[1],"linhas":{"SYS":1,"DIA":1,"PULSE":1},"frames_estaveis":5}
def ler_display(f,cfg,c):
    return SEQ.pop(0) if SEQ else {"SYS":121,"DIA":79,"PULSE":72}, None
