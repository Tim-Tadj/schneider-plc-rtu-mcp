"""Interface IIDs of secondary UDE dual interfaces."""

# Interface IIDs (HKCR\Interface). Several UDE objects expose their newer
# members only on secondary dual interfaces, which the default dispinterface
# does not include — reach them via QueryInterface wrapped as IDispatch.
IIDS = {
    "IProject3": "{A134651F-EA3A-46DF-91EF-02E19D626EB6}",
    "IConfiguration2": "{85E5D9DF-3498-452C-9338-08A67CD312C2}",
    "IBus": "{07BC0875-8488-4FA4-9502-C19E0D9A1443}",
    "IBuses": "{601680D3-CDE5-4A5D-A258-504B5199121E}",
    "IDrops": "{43390B2E-629C-44A0-8267-ECC4AE65E626}",
    "IRacks": "{D262E9A3-12F7-4A64-9B05-DD19513028E2}",
    "IModules": "{648B3134-82F0-4DD9-A522-3FB8AF1DC017}",
    "IDrop": "{06F5F958-C8DC-4278-9BDD-FA96A874BE11}",
    "IRack": "{952F5893-8F98-49E2-BFBD-A5F787D2BF7D}",
    "IModule": "{2E487801-819E-41F3-9C93-B3796B4708A6}",
    "IPServerDtmRoot": "{F96F4679-9265-4520-9481-38C3B1595466}",
    "IPServerDtm": "{90B58E1F-4E87-4180-BE3B-D90DCCAF2752}",
    "IPServerDtms": "{BFBCEE54-1F69-4D94-B2D3-9DAA29C01566}",
}
