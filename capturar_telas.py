import sys, os, subprocess, traceback
sys.path.insert(0, "/home/claude/arih_qr")
os.environ.update(ARIH_JANELA="1", ARIH_MONITOR="1920x1080+0+0", ARIH_TOUCH="1920x1080+1920+0")
import interface_arih as A
A.USAR_BOTAO_EMERGENCIA = False
A.esconder_barra = lambda: False
import tkinter as tk
root = tk.Tk(); app = A.ARIHApp(root)
root.report_callback_exception = lambda *a: traceback.print_exception(*a)
P = A.paciente
OUT = "/home/claude/en_test/shots"
A.ler_balanca = lambda ev: (None if ev.wait(0.8) else 78.4)
def dados():
    P.update(nome="Maria Silva", cpf="529.982.247-25", data_nascimento="15/08/1988",
             altura=1.74, peso=78.4, temperatura=36.5, spo2=98, bpm=72,
             pressao_sistolica=121, pressao_diastolica=79,
             sintomas=["Fever (7/10)"], condicoes=["Hypertension"], medicamentos=[], alergias=[])
    app.digitos_cpf = "52998224725"; app.digitos_nascimento = "15081988"; app.digitos_altura="174"
passos = [("inicio", lambda: app.tela_inicio(), 2500),
          ("nascimento", lambda: (dados(), app.tela_nascimento()), 2500),
          ("altura", lambda: (dados(), app.tela_altura_informada()), 2500),
          ("lista", lambda: (dados(), app.tela_lista("sintomas")), 2500),
          ("peso", lambda: (dados(), app.tela_medindo_peso()), 4000),
          ("resumo", lambda: (dados(), app.tela_resumo()), 2500),
          ("celular", lambda: (dados(), app.tela_celular_qr()), 2500)]
i=[0]
def prox():
    if i[0]>=len(passos): root.destroy(); return
    n,f,e=passos[i[0]]
    try: f()
    except Exception: traceback.print_exc()
    i[0]+=1
    def cap():
        subprocess.run(["import","-window","root",f"{OUT}/{n}.png"]); prox()
    root.after(e,cap)
root.after(1500,prox); root.mainloop()
